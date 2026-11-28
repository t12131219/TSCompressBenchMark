#ifndef TS_STAGES_H
#define TS_STAGES_H
#include "ts.h"
#include <time.h>

static inline uint64_t stage_clock(clockid_t clock){
 struct timespec t;
 clock_gettime(clock,&t);
 return (uint64_t)t.tv_sec*1000000000u+t.tv_nsec;
}
static inline ts_stage_time stage_now(void){
 return (ts_stage_time){stage_clock(CLOCK_MONOTONIC),stage_clock(CLOCK_THREAD_CPUTIME_ID)};
}
static inline ts_stage_time stage_start(const ts_stage_report *report){
 return report?stage_now():(ts_stage_time){0};
}
static inline void stage_add(ts_stage_time *total,ts_stage_time start){
 total->wall_ns+=stage_clock(CLOCK_MONOTONIC)-start.wall_ns;
 total->cpu_ns+=stage_clock(CLOCK_THREAD_CPUTIME_ID)-start.cpu_ns;
}

#endif
