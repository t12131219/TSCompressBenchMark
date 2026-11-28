#ifndef SERF_XOR_FIXED_C_H
#define SERF_XOR_FIXED_C_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct serf_xor_context serf_xor_context;
typedef struct {unsigned width;double epsilon;unsigned window;long adjustment;} serf_xor_config;
/* C ABI of the C++ core, not independent C implementation. Returns0/-1.
 * Original floating error limitations preserved. Separate contexts per stream
 * direction; blocks must be decoded in order. Discard context after failure. */
int serf_xor_create(const serf_xor_config*,serf_xor_context**);
void serf_xor_destroy(serf_xor_context*);
const char* serf_xor_last_error(void);
/* Outputs owned by context and invalidated on next call; do not free them.
 * Values are aligned float/double arrays per width. count 1..65535. */
int serf_xor_encode(serf_xor_context*,const void*,size_t count,
                    const uint8_t** output,size_t* bytes,uint64_t* bits);
int serf_xor_decode(serf_xor_context*,const uint8_t*,size_t bytes,size_t limit,
                    const void** values,size_t* count);
/* Additive online block lifecycle. Real AddValue coding on each add/append,
 * native Close on finish with exact declared count1..65535. XOR state survives
 * finish; reset clears BOTH directions/unfinished block. Pair decoder resets.
 * Errors require reset/destroy. Effective normal f32 epsilon conversion is
 * queried separately from requested epsilon; no strict epsilon guarantee. */
int serf_xor_begin(serf_xor_context*,size_t);
int serf_xor_append(serf_xor_context*,const void*,size_t);
int serf_xor_add(serf_xor_context*,const void*);
int serf_xor_finish(serf_xor_context*,const uint8_t**,size_t*,uint64_t*);
int serf_xor_reset(serf_xor_context*);
int serf_xor_get_config(const serf_xor_context*,serf_xor_config*);
int serf_xor_pending(const serf_xor_context*,size_t*);
#ifdef __cplusplus
}
#endif
#endif
