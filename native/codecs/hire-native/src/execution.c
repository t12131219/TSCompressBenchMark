/* Thin execution adapter. Frozen TurboRC/libsais algorithms remain unchanged. */
#define _POSIX_C_SOURCE 200809L
#include "internal.h"
#include "turborc.h"
#include <time.h>
#include <cpuid.h>
#ifdef HIRE_OPENMP
#include <omp.h>
#include <stdatomic.h>
#endif
static int detect_cpu(void) {
 unsigned int a, b, c, d;
 if (!__get_cpuid(1, &a, &b, &c, &d) || !(c & bit_CMPXCHG16B)) return 0;
 if (!__get_cpuid(0x80000001, &a, &b, &c, &d) || !(c & bit_LAHF_LM)) return 0;
 __builtin_cpu_init();
 return __builtin_cpu_supports("sse3") && __builtin_cpu_supports("ssse3") &&
        __builtin_cpu_supports("sse4.1") && __builtin_cpu_supports("sse4.2") &&
        __builtin_cpu_supports("popcnt") && __builtin_cpu_supports("avx2") &&
        __builtin_cpu_supports("bmi") && __builtin_cpu_supports("bmi2") &&
        __builtin_cpu_supports("fma") && __builtin_cpu_supports("f16c") &&
        __builtin_cpu_supports("lzcnt") && __builtin_cpu_supports("movbe");
}

static int cpu_supported;
__attribute__((constructor)) static void hire_init_cpu(void) { cpu_supported = detect_cpu(); }
int hire_cpu_supported(void) { return cpu_supported; }

static uint32_t requested=1;
static hire_execution_info info;
static _Thread_local hire_adapter_info adapter_info;

static uint64_t hi_clock_ns(clockid_t clock) {
 struct timespec now;
 clock_gettime(clock, &now);
 return (uint64_t)now.tv_sec * UINT64_C(1000000000) + (uint64_t)now.tv_nsec;
}
hi_adapter_clock hi_adapter_start(void) {
 return (hi_adapter_clock){hi_clock_ns(CLOCK_MONOTONIC), hi_clock_ns(CLOCK_THREAD_CPUTIME_ID)};
}
void hi_adapter_end(hi_adapter_clock start, size_t input, size_t output, size_t allocated) {
 adapter_info = (hire_adapter_info){hi_clock_ns(CLOCK_MONOTONIC) - start.wall_ns,
     hi_clock_ns(CLOCK_THREAD_CPUTIME_ID) - start.cpu_ns, input, output, allocated};
}
void hire_get_adapter_info(hire_adapter_info *out) {
 *out = adapter_info;
}
#ifdef HIRE_OPENMP
static atomic_uint max_team,regions;
static atomic_uint_fast64_t workers;
/* Linker wrapping observes worker regions created by the actual static libsais
 * objects, never by a separate diagnostic parallel loop. GNU ABI on Linux. */
typedef struct {void (*fn)(void*);void *data;} hi_parallel;
void __real_GOMP_parallel(void (*fn)(void*),void*,unsigned,unsigned);
static void hi_worker(void *argument) {
 hi_parallel *p=(hi_parallel*)argument;
 unsigned team=(unsigned)omp_get_num_threads(),id=(unsigned)omp_get_thread_num();
 unsigned old=atomic_load_explicit(&max_team,memory_order_relaxed);
 while(old<team && !atomic_compare_exchange_weak_explicit(&max_team,&old,team,memory_order_relaxed,memory_order_relaxed)){}
 if(id<64)atomic_fetch_or_explicit(&workers,UINT64_C(1)<<id,memory_order_relaxed);
 p->fn(p->data);
}
void __wrap_GOMP_parallel(void (*fn)(void*),void *data,unsigned count,unsigned flags) {
 hi_parallel p={fn,data};
 atomic_fetch_add_explicit(&regions,1,memory_order_relaxed);
 __real_GOMP_parallel(hi_worker,&p,count,flags);
}
#endif
static uint32_t configured(void) {
#ifdef HIRE_OPENMP
 unsigned limit=(unsigned)omp_get_thread_limit();
 return requested<limit?requested:limit;
#else
 return 1;
#endif
}
int hire_set_threads(uint32_t threads) {
 if(!threads || threads>64)return -1;
#ifdef HIRE_OPENMP
 if(omp_in_parallel())return -1; /* nested host parallel workload not supported */
#else
 if(threads!=1)return -1;
#endif
 requested=threads;hi_execution_begin();return 0;
}
void hi_execution_begin(void) {
 memset(&info,0,sizeof(info));info.max_team_threads=1;
#ifdef HIRE_OPENMP
 atomic_store(&max_team,1);atomic_store(&regions,0);atomic_store(&workers,0);
#endif
}
void hire_get_execution(hire_execution_info *out) {
 if(!out)return;
 *out=info;out->requested_threads=requested;out->configured_threads=configured();
#ifdef HIRE_OPENMP
 out->openmp=1;out->max_team_threads=atomic_load(&max_team);
 out->parallel_regions=atomic_load(&regions);out->worker_mask=atomic_load(&workers);
#endif
}
size_t hi_entropy_encode(unsigned char *in,size_t bytes,unsigned char *out) {
 hi_execution_begin();info.direction=1;info.entropy_input_bytes=bytes;
 return rcbwtenc(in,bytes,out,9,configured(),1);
}
size_t hi_entropy_decode(unsigned char *in,size_t bytes,unsigned char *out) {
 hi_execution_begin();info.direction=2;info.entropy_input_bytes=bytes;
 return rcbwtdec(in,bytes,out,9,configured());
}
