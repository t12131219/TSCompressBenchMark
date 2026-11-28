/* Native Prometheus XOR2 codec, C11. Apache-2.0; see LICENSE and NOTICE. */
#ifndef GORILLA_XOR2_NATIVE_H
#define GORILLA_XOR2_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#define X2_STALE_NAN UINT64_C(0x7ff0000000000002)
typedef enum { X2_OK=0, X2_INVALID, X2_NOMEM, X2_OVERFLOW, X2_TRUNCATED, X2_CORRUPT, X2_LIMIT } x2_status;
/* All arithmetic is on original bits; no NaN canonicalization. ST=0 means absent. */
typedef struct { int64_t timestamp; uint64_t bits; int64_t start_timestamp; } x2_sample;
typedef struct { uint8_t *data; size_t size; } x2_buffer;
typedef struct { x2_sample *data; size_t count; } x2_array;
/* One original-format block, 0..65535 samples. No extra framing or CRC.
 * Output structs must be fresh, or their previous storage already released.
 * No overlapping input/output. Functions clear outputs on failure; owned
 * result storage must be released with x2_free. No mutable global state.
 * Signed timestamp/ST arithmetic follows Go's two's-complement wraparound. */
x2_status x2_compress_bound(size_t count,size_t *bound);
x2_status x2_compress(const x2_sample *samples,size_t count,x2_buffer *out);
/* Structural, length and padding checks; max_values bounds allocation.
 * The original format has no checksum and cannot detect every mutation. */
x2_status x2_decompress(const uint8_t *data,size_t size,size_t max_values,x2_array *out);
/* Stateful codec extension shared by the two batch libraries. The C/C++ batch
 * kernels remain independent. One context must not be used concurrently.
 * create/reset retain compressed workspace only, bounded by max_values<=65535.
 * append encodes immediately; snapshot copies a complete original-format chunk
 * without closing it; finish closes (idempotent). No whole-column raw cache. */
typedef struct x2_encoder x2_encoder;
typedef struct x2_iterator x2_iterator;
x2_status x2_encoder_create(size_t max_values, x2_encoder **out);
x2_status x2_encoder_append(x2_encoder*, const x2_sample*, size_t count);
x2_status x2_encoder_snapshot(const x2_encoder*, x2_buffer*);
x2_status x2_encoder_finish(x2_encoder*, x2_buffer*);
x2_status x2_encoder_reset(x2_encoder*);
/* Resume an existing complete chunk: scan validates grammar/restores predictors,
 * copy retains original compressed bits. On failure discard/reset the context. */
x2_status x2_encoder_resume(x2_encoder*, const uint8_t*, size_t bytes);
x2_status x2_encoder_progress(const x2_encoder*, size_t *values, size_t *data_bits, size_t *workspace_bytes);
void x2_encoder_destroy(x2_encoder*);
/* Borrow complete immutable bytes; no sample array allocation. next/seek return
 * present=0 at EOF and persistent error on invalid grammar. Drain to validate
 * final byte/padding. Seek is forward-only, returns current when current.t>=t;
 * chronological first-at-or-after semantics require nondecreasing timestamps.
 * Reset reuses the iterator object and clears any failure. */
x2_status x2_iterator_create(const uint8_t*, size_t bytes, size_t max_values, x2_iterator **out);
x2_status x2_iterator_reset(x2_iterator*, const uint8_t*, size_t bytes, size_t max_values);
x2_status x2_iterator_next(x2_iterator*, x2_sample*, int *present);
x2_status x2_iterator_seek(x2_iterator*, int64_t timestamp, x2_sample*, int *present);
void x2_iterator_destroy(x2_iterator*);
void x2_free(void *p);
const char *x2_strerror(x2_status status);
#ifdef __cplusplus
}
#endif
#endif
