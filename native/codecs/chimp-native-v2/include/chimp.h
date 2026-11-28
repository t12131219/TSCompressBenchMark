/* Native Chimp / ChimpN. Algorithm: Liakos, Papakonstantinopoulou, Kotidis.
 * See NOTICE and reference/LICENCE.md. All sizes are bytes unless stated. */
#ifndef CHIMP_NATIVE_H
#define CHIMP_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    CP_OK = 0, CP_INVALID, CP_NOMEM, CP_OVERFLOW, CP_TRUNCATED,
    CP_CORRUPT, CP_LIMIT, CP_RESERVED
} cp_status;
typedef enum { CP_CHIMP = 0, CP_CHIMPN = 1 } cp_algorithm;
typedef struct {
    cp_algorithm algorithm;
    unsigned width;       /* 32 or 64: raw IEEE binary32/binary64 words */
    unsigned window;      /* Chimp: 1; ChimpN: power of two in [1, 4096] */
} cp_options;
typedef struct { uint8_t *data; size_t size; } cp_buffer;
typedef struct { void *data; size_t count; cp_options options; } cp_array;

/* Inputs are contiguous native-endian words: float/uint32_t or double/uint64_t.
 * Input NULL is valid only for count=0. Use fresh/zeroed output structs;
 * functions zero outputs on failure, never free previously owned outputs.
 * Free successful data with cp_free. No globals are mutated; calls are reentrant.
 * Input/output storage must not overlap. */
cp_status cp_compress_bound(size_t count, cp_options options, size_t *bound);
cp_status cp_compress(const void *values, size_t count, cp_options options,
                      cp_buffer *output);
/* Optional bit counts are returned out of band, never stored in the stream.
 * Canonical NaN (0x7ff8000000000000 / 0x7fc00000) is reserved: CP_RESERVED.
 * Output matches upstream close(), including sentinel, zero bit and padding. */
cp_status cp_compress_ex(const void *values, size_t count, cp_options options,
                         cp_buffer *output, uint64_t *data_bits, uint64_t *stream_bits);
/* Supply the same options used to encode. No header or CRC is present.
 * max_values is a mandatory allocation limit (0 permits only empty streams).
 * Structural checks cannot detect every corruption or incorrect option. */
cp_status cp_decompress(const uint8_t *frame, size_t bytes, cp_options options, size_t max_values,
                        cp_array *output);
void cp_free(void *ptr);
const char *cp_strerror(cp_status status);
/* Incremental Java-exact sentinel stream. Each append encodes immediately; no raw input
 * column is retained. Completed stream becomes available at finish.
 * max_values is a caller quota. After finish append/finish reject until reset.
 * reset retains workspace, resets prediction/history and count. Each object
 * requires exclusive use; independent objects are reentrant. */
typedef struct cp_encoder cp_encoder;
typedef struct cp_reader cp_reader;
typedef struct {
    size_t count, frame_capacity, model_bytes, complete_payload_bytes;
    uint64_t payload_bits;
    unsigned pending_bits;
} cp_progress;
cp_status cp_encoder_create(cp_options options, size_t max_values, cp_encoder **out);
cp_status cp_encoder_append(cp_encoder *encoder, const void *values, size_t count);
/* Canonical positive NaN is reserved. append prechecks a complete call and
 * returns CP_RESERVED without changing state. Other NaN payloads are data.
 * finish appends sentinel + zero bit + byte padding exactly as upstream. */
cp_status cp_encoder_finish(cp_encoder *encoder, cp_buffer *out);
cp_status cp_encoder_finish_ex(cp_encoder *encoder, cp_buffer *out,
                               uint64_t *data_bits, uint64_t *stream_bits);
cp_status cp_encoder_progress(const cp_encoder *encoder, cp_progress *out);
cp_status cp_encoder_reset(cp_encoder *encoder);
void cp_encoder_destroy(cp_encoder *encoder);
/* Reader borrows the complete stream (immutable until destroy).
 * open validates options/length, next validates tokens lazily; drain to validate
 * the full token grammar. No full reconstructed column is allocated.
 * has_value=0 indicates end, repeatable; word holds raw bits (high32=0 for f32).
 * Token/quota failure poisons the reader until reset. No CRC/header exists. */
cp_status cp_reader_open(const uint8_t *frame, size_t bytes, cp_options options, size_t max_values,
                         cp_reader **out);
cp_status cp_reader_next(cp_reader *reader, uint64_t *word, int *has_value);
cp_status cp_reader_reset(cp_reader *reader);
void cp_reader_destroy(cp_reader *reader);
#ifdef __cplusplus
}
#endif
#endif
