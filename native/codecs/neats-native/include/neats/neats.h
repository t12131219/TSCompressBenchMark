#ifndef NEATS_NATIVE_H
#define NEATS_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifndef NTS_EXPORT
#define NTS_EXPORT __attribute__((visibility("default")))
#endif
#ifdef __cplusplus
extern "C" {
#endif
enum nts_algorithm { NTS_NEATS = 1, NTS_LEATS = 2 };
enum nts_status { NTS_OK = 0, NTS_INVALID = 1, NTS_NOMEM = 2, NTS_INTERNAL = 3 };
/* C ABI backed by the same C++ core, NOT an independent pure-C algorithm.
 * Returned allocations belong to the caller and must be passed to nts_free.
 * Functions return a status; nts_last_error() is thread-local diagnostic text.
 * Decode also validates serialized structures before calling SDSL's loader.
 */
typedef struct nts_loaded nts_loaded;
typedef struct {int algorithm,max_bpc,coefficient_bits,model_cost_only;} nts_configuration;
typedef struct {int backend;uint32_t lanes;uint64_t native_calls;} nts_execution;
NTS_EXPORT int nts_compress_integers(const int64_t*,size_t,const nts_configuration*,uint8_t**,size_t*);
NTS_EXPORT int nts_load(const uint8_t*,size_t,size_t,nts_loaded**);
NTS_EXPORT void nts_loaded_destroy(nts_loaded*);
NTS_EXPORT int nts_loaded_models(const nts_loaded*,uint64_t counts[4]);
NTS_EXPORT int nts_loaded_info(const nts_loaded*,size_t*,nts_configuration*,nts_execution*);
/* backend 0=scalar, 1=actual upstream SIMD. NeaTS range scan uses SIMD. */
NTS_EXPORT int nts_loaded_decode_integers(nts_loaded*,int,int64_t**,size_t*);
NTS_EXPORT int nts_loaded_access_integers(nts_loaded*,const uint32_t*,size_t,int64_t**,size_t*);
NTS_EXPORT int nts_loaded_range_integers(nts_loaded*,uint32_t,uint32_t,int,int64_t**,size_t*);
NTS_EXPORT void nts_free(void *allocation);
NTS_EXPORT const char *nts_last_error(void);
#ifdef __cplusplus
}
#endif
#endif
