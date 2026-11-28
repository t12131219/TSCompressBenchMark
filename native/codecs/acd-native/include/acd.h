#ifndef ACD_NATIVE_H
#define ACD_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* ACD master 5f2312a, precisionBits=64. All 64-bit patterns are preserved.
 * One original-format block contains 1..512 int64 words. No added frame.
 * Return: 0 success, -1 invalid argument/stream, -2 capacity, -3 Zstd/OOM.
 * Extended contexts also return -4 on original one-byte header overflow.
 * used is set only on success. Caller owns all input/output buffers.
 * Each thread must own its own context. No mutable process-wide state. */
typedef struct acd_context acd_context;
acd_context *acd_create(void);
void acd_destroy(acd_context *);
size_t acd_bound(size_t n);
int acd_c_encode(acd_context *, const int64_t *, size_t, uint8_t *, size_t,
                 size_t *);
int acd_c_decode(acd_context *, const uint8_t *, size_t, int64_t *, size_t,
                 size_t *);
/* IEEE pair layout: float32 sign x,y; exponent x,y; mantissa x,y.
 * Unlike upstream IEEEDecodeFloat, this decoder restores both sign bits. */
uint64_t acd_pack_pair(float x, float y);
void acd_unpack_pair(uint64_t word, float *x, float *y);
uint64_t acd_morton_pair(float x, float y);
void acd_unmorton_pair(uint64_t word, float *x, float *y);
const char *acd_zstd_version(void);
/* Optional original-format larger blocks; existing acd_create stays at 512.
 * max_words: 1..1048576. No hidden block splitting. -4 means the original
 * one-byte header cannot represent this block; caller must explicitly choose
 * smaller blocks. precisionBits is ignored by upstream self-adaptation, so no
 * invented lossy precision setting or Zstd worker option is exposed here. */
acd_context *acd_create_ex(size_t max_words);
size_t acd_max_words(const acd_context *);
/* Persistent context + Zstd objects + retained arrays; excludes caller
 * buffers, C stack workspace and C++ per-call vectors. */
size_t acd_workspace_bytes(const acd_context *);
size_t acd_bound_for(const acd_context *, size_t n);
unsigned acd_adaptive_level(size_t segment_words);

#ifdef __cplusplus
}
#endif
#endif
