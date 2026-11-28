/* FPC 1.1 FILE operations on GNU memory streams. */
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#undef stdin
#undef stdout
static FILE *fpc_input, *fpc_output;
#define stdin fpc_input
#define stdout fpc_output
#define main fpc_original_program_main
#include "fpc-original.c"
#undef main
#undef stdin
#undef stdout

static uint64_t ns(clockid_t clock) {
    struct timespec t;
    clock_gettime(clock, &t);
    return (uint64_t)t.tv_sec * UINT64_C(1000000000) + t.tv_nsec;
}

typedef struct { uint64_t wall_ns, cpu_ns; } fpc_time;
typedef struct { fpc_time open, codec, close; } fpc_measurement;

static fpc_time now(void) {
    return (fpc_time){ns(CLOCK_MONOTONIC), ns(CLOCK_THREAD_CPUTIME_ID)};
}

static fpc_time since(fpc_time start) {
    fpc_time end = now();
    return (fpc_time){end.wall_ns - start.wall_ns, end.cpu_ns - start.cpu_ns};
}

static int run_fpc(const void *data, size_t size, int encode, int level,
                   char **result, size_t *bytes, fpc_measurement *timing) {
    *result = NULL;
    *bytes = 0;
    fpc_time start = now();
    fpc_input = fmemopen((void *)data, size, "rb");
    if (!fpc_input) return 2;
    fpc_output = open_memstream(result, bytes);
    if (!fpc_output) {
        fclose(fpc_input);
        return 2;
    }
    timing->open = since(start);

    start = now();
    if (encode) Compress(level);
    else Decompress();
    timing->codec = since(start);

    start = now();
    int bad = ferror(fpc_input) || ferror(fpc_output);
    bad |= fclose(fpc_input) != 0;
    bad |= fclose(fpc_output) != 0;
    timing->close = since(start);
    fpc_input = fpc_output = NULL;
    if (bad || !*result || !*bytes) {
        free(*result);
        *result = NULL;
        *bytes = 0;
        return 3;
    }
    return 0;
}

int fpc_encode_frame_level(const void *data, size_t rows, int level,
                           char **result, size_t *bytes, fpc_measurement *timing) {
    if (!data || !rows || rows > SIZE_MAX / 8 || level < 0 || level > 24) return 1;
    return run_fpc(data, rows * 8, 1, level, result, bytes, timing);
}

int fpc_decode_frame(const void *data, size_t size, char **result, size_t *bytes,
                     fpc_measurement *timing) {
    if (!data || !size) return 1;
    return run_fpc(data, size, 0, 0, result, bytes, timing);
}

void fpc_release(void *p) { free(p); }
