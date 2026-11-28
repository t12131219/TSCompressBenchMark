#ifndef SERF_QT_FIXED_C_H
#define SERF_QT_FIXED_C_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct serf_qt_context serf_qt_context;
typedef struct {unsigned width; double epsilon;} serf_qt_config;
/* C ABI of the C++ core; not a separate pure-C implementation.
 * Returns 0 on success, -1 on error. Error text is thread-local.
 * Original numerical rounding limitations are preserved. */
int serf_qt_create(const serf_qt_config*,serf_qt_context**);
void serf_qt_destroy(serf_qt_context*);
const char* serf_qt_last_error(void);
/* All outputs are owned by context; treat them as invalid after next call.
 * Values are float/double per width, correctly aligned, count 1..65535. */
int serf_qt_encode(serf_qt_context*,const void* values,size_t count,
                   const uint8_t** output,size_t* bytes,uint64_t* bits);
int serf_qt_decode(serf_qt_context*,const uint8_t* input,size_t bytes,size_t limit,
                   const void** values,size_t* count);
/* Additive online encoder: begin declares count; add/append feeds the core now.
 * finish requires exact count. Qt blocks independent, no cross-block learning.
 * reset clears unfinished block/outputs. After error reset/destroy. get_config
 * returns original effective .99f/.999 epsilon, not a strict error guarantee. */
int serf_qt_begin(serf_qt_context*,size_t);
int serf_qt_append(serf_qt_context*,const void*,size_t);
int serf_qt_add(serf_qt_context*,const void*);
int serf_qt_finish(serf_qt_context*,const uint8_t**,size_t*,uint64_t*);
int serf_qt_reset(serf_qt_context*);
int serf_qt_get_config(const serf_qt_context*,serf_qt_config*);
int serf_qt_pending(const serf_qt_context*,size_t*);
#ifdef __cplusplus
}
#endif
#endif
