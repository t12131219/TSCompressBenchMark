#define _POSIX_C_SOURCE 200809L
#include "xor2.h"
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define STATUS x2_status
#define SAMPLE x2_sample
#define BUFFER x2_buffer
#define ENCODER x2_encoder
#define ENCODER_CREATE x2_encoder_create
#define ENCODER_APPEND x2_encoder_append
#define ENCODER_SNAPSHOT x2_encoder_snapshot
#define ENCODER_DESTROY x2_encoder_destroy
#define ENCODER_RESUME x2_encoder_resume
#define ENCODER_FINISH x2_encoder_finish
#define RELEASE x2_free
#include "gorilla_resume.inc"

static uint64_t elapsed_ns(struct timespec a, struct timespec b) {
    return (uint64_t)(b.tv_sec - a.tv_sec) * UINT64_C(1000000000) + (uint64_t)(b.tv_nsec - a.tv_nsec);
}

static int encode(const uint8_t *prior, size_t prior_bytes,
                   const int64_t *timestamps, const uint64_t *values,
                   const int64_t *start_timestamps, size_t count,
                   size_t split, size_t *prefix_size,
                   uint8_t **frame, size_t *frame_size,
                   uint64_t *wall_ns, uint64_t *cpu_ns,
                   uint64_t *layout_wall_ns, uint64_t *layout_cpu_ns,
                   size_t *layout_allocated_bytes) {
    if ((count && (!timestamps || !values)) || !frame || !frame_size || !prefix_size ||
        (split && split >= count) || !wall_ns || !cpu_ns ||
        !layout_wall_ns || !layout_cpu_ns || !layout_allocated_bytes) return X2_INVALID;
    if (count > SIZE_MAX / sizeof(x2_sample)) return X2_OVERFLOW;
    struct timespec layout_start, layout_end, cpu_start, cpu_end;
    clock_gettime(CLOCK_MONOTONIC, &layout_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    x2_sample *samples = count ? malloc(count * sizeof(*samples)) : NULL;
    if (count && !samples) return X2_NOMEM;
    for (size_t i = 0; i < count; ++i) {
        samples[i].timestamp = timestamps[i];
        samples[i].bits = values[i];
        samples[i].start_timestamp = start_timestamps ? start_timestamps[i] : 0;
    }
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &layout_end);
    *layout_wall_ns = elapsed_ns(layout_start, layout_end);
    *layout_cpu_ns = elapsed_ns(cpu_start, cpu_end);
    *layout_allocated_bytes = count * sizeof(*samples);

    x2_buffer encoded = {0};
    struct timespec wall_start, wall_end;
    clock_gettime(CLOCK_MONOTONIC, &wall_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    *prefix_size = 0;
    x2_status status;
    if (prior) {
        x2_encoder *writer = NULL;
        const size_t saved = ((size_t)prior[0] << 8) | prior[1];
        status = count <= 65535 - saved ? x2_encoder_create(saved + count, &writer) : X2_LIMIT;
        if (!status) status = x2_encoder_resume(writer, prior, prior_bytes);
        if (!status) status = x2_encoder_append(writer, samples, count);
        if (!status) status = x2_encoder_finish(writer, &encoded);
        x2_encoder_destroy(writer);
    } else {
        status = split ? compress_resumed(samples, count, split, &encoded, prefix_size)
                       : x2_compress(samples, count, &encoded);
    }
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &wall_end);
    *wall_ns = elapsed_ns(wall_start, wall_end);
    *cpu_ns = elapsed_ns(cpu_start, cpu_end);
    free(samples);
    if (status != X2_OK) return status;
    *frame = encoded.data;
    *frame_size = encoded.size;
    return X2_OK;
}

int bb_xor2_encode(const int64_t *timestamps, const uint64_t *values,
                   const int64_t *start_timestamps, size_t count,
                   size_t split, size_t *prefix_size,
                   uint8_t **frame, size_t *frame_size,
                   uint64_t *wall_ns, uint64_t *cpu_ns,
                   uint64_t *layout_wall_ns, uint64_t *layout_cpu_ns,
                   size_t *layout_allocated_bytes) {
    return encode(NULL, 0, timestamps, values, start_timestamps, count, split, prefix_size,
                  frame, frame_size, wall_ns, cpu_ns, layout_wall_ns, layout_cpu_ns, layout_allocated_bytes);
}

int bb_xor2_append_saved(const uint8_t *prior, size_t prior_bytes,
                         const int64_t *timestamps, const uint64_t *values,
                         const int64_t *start_timestamps, size_t count,
                         uint8_t **frame, size_t *frame_size,
                         uint64_t *wall_ns, uint64_t *cpu_ns,
                         uint64_t *layout_wall_ns, uint64_t *layout_cpu_ns,
                         size_t *layout_allocated_bytes) {
    size_t unused_prefix_size;
    if (!prior || prior_bytes < 3) return X2_TRUNCATED;
    return encode(prior, prior_bytes, timestamps, values, start_timestamps, count, 0, &unused_prefix_size,
                  frame, frame_size, wall_ns, cpu_ns, layout_wall_ns, layout_cpu_ns, layout_allocated_bytes);
}

int bb_xor2_decode(const uint8_t *frame, size_t frame_size, size_t count,
                   uint8_t **timestamps, uint8_t **values, uint8_t **start_timestamps,
                   uint64_t *wall_ns, uint64_t *cpu_ns,
                   uint64_t *layout_wall_ns, uint64_t *layout_cpu_ns,
                   size_t *layout_allocated_bytes) {
    if (!frame || !timestamps || !values || !wall_ns || !cpu_ns ||
        !layout_wall_ns || !layout_cpu_ns || !layout_allocated_bytes) return X2_INVALID;
    x2_array decoded = {0};
    struct timespec wall_start, wall_end, cpu_start, cpu_end;
    clock_gettime(CLOCK_MONOTONIC, &wall_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    x2_status status = x2_decompress(frame, frame_size, count, &decoded);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &wall_end);
    *wall_ns = elapsed_ns(wall_start, wall_end);
    *cpu_ns = elapsed_ns(cpu_start, cpu_end);
    if (status != X2_OK) return status;
    if (decoded.count != count || count > SIZE_MAX / 8) {
        x2_free(decoded.data); return X2_CORRUPT;
    }
    struct timespec layout_start, layout_end;
    clock_gettime(CLOCK_MONOTONIC, &layout_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    uint8_t *ts = count ? malloc(count * 8) : NULL;
    uint8_t *vs = count ? malloc(count * 8) : NULL;
    uint8_t *st = count && start_timestamps ? malloc(count * 8) : NULL;
    if (count && (!ts || !vs || (start_timestamps && !st))) {
        free(ts); free(vs); free(st); x2_free(decoded.data); return X2_NOMEM;
    }
    for (size_t i = 0; i < count; ++i) {
        if (!st && decoded.data[i].start_timestamp != 0) {
            free(ts); free(vs); x2_free(decoded.data); return X2_CORRUPT;
        }
        memcpy(ts + i * 8, &decoded.data[i].timestamp, 8);
        memcpy(vs + i * 8, &decoded.data[i].bits, 8);
        if (st) memcpy(st + i * 8, &decoded.data[i].start_timestamp, 8);
    }
    x2_free(decoded.data);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &layout_end);
    *layout_wall_ns = elapsed_ns(layout_start, layout_end);
    *layout_cpu_ns = elapsed_ns(cpu_start, cpu_end);
    *layout_allocated_bytes = count * (start_timestamps ? 24 : 16);
    *timestamps = ts;
    *values = vs;
    if (start_timestamps) *start_timestamps = st;
    return X2_OK;
}

void bb_xor2_free(void *pointer) { free(pointer); }
void bb_xor2_buffer_free(void *pointer) { x2_free(pointer); }
