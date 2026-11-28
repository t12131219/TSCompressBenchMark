#define _POSIX_C_SOURCE 200809L
#include "gorilla.h"
#include <stdlib.h>
#include <string.h>
#include <time.h>

static g_status compress_reopened(const g_sample *samples, size_t count, size_t split,
                                  g_buffer *out, size_t *prefix_size) {
    g_encoder *writer = NULL;
    g_status status = g_encoder_create(count, &writer);
    if (!status) status = g_encoder_append(writer, samples, split);
    if (!status) status = g_encoder_reopen(writer, prefix_size);
    if (!status) status = g_encoder_append(writer, samples + split, count - split);
    if (!status) status = g_encoder_finish(writer, out);
    g_encoder_destroy(writer);
    return status;
}

static uint64_t elapsed_ns(struct timespec a, struct timespec b) {
    return (uint64_t)(b.tv_sec - a.tv_sec) * UINT64_C(1000000000) + (uint64_t)(b.tv_nsec - a.tv_nsec);
}

static int encode(const uint8_t *prior, size_t prior_bytes,
                  const int64_t *timestamps, const uint64_t *values, size_t count,
                   size_t split, size_t *prefix_size,
                      uint8_t **frame, size_t *frame_size,
                      uint64_t *wall_ns, uint64_t *cpu_ns,
                      uint64_t *layout_wall_ns, uint64_t *layout_cpu_ns,
                      size_t *layout_allocated_bytes) {
    if ((count && (!timestamps || !values)) || !frame || !frame_size || !prefix_size ||
        (split && split >= count) || !wall_ns || !cpu_ns ||
        !layout_wall_ns || !layout_cpu_ns || !layout_allocated_bytes) return G_INVALID;
    if (count > SIZE_MAX / sizeof(g_sample)) return G_OVERFLOW;
    struct timespec layout_start, layout_end, cpu_start, cpu_end;
    clock_gettime(CLOCK_MONOTONIC, &layout_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    g_sample *samples = count ? malloc(count * sizeof(*samples)) : NULL;
    if (count && !samples) return G_NOMEM;
    for (size_t i = 0; i < count; ++i) {
        samples[i].timestamp = timestamps[i];
        samples[i].bits = values[i];
    }
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &layout_end);
    *layout_wall_ns = elapsed_ns(layout_start, layout_end);
    *layout_cpu_ns = elapsed_ns(cpu_start, cpu_end);
    *layout_allocated_bytes = count * sizeof(*samples);

    g_buffer encoded = {0};
    struct timespec wall_start, wall_end;
    clock_gettime(CLOCK_MONOTONIC, &wall_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    *prefix_size = 0;
    g_status status;
    if (prior && !count) {
        encoded.data = malloc(prior_bytes);
        status = encoded.data ? G_OK : G_NOMEM;
        if (!status) {
            memcpy(encoded.data, prior, prior_bytes);
            encoded.size = prior_bytes;
        }
    } else if (prior) {
        g_encoder *writer = NULL;
        const size_t saved = ((size_t)prior[0] << 8) | prior[1];
        status = count <= 65535 - saved ? g_encoder_create(saved + count, &writer) : G_LIMIT;
        if (!status) status = g_encoder_resume_aligned(writer, prior, prior_bytes);
        if (!status) status = g_encoder_append(writer, samples, count);
        if (!status) status = g_encoder_finish(writer, &encoded);
        g_encoder_destroy(writer);
    } else {
        status = split ? compress_reopened(samples, count, split, &encoded, prefix_size)
                       : g_compress(samples, count, &encoded);
    }
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &wall_end);
    *wall_ns = elapsed_ns(wall_start, wall_end);
    *cpu_ns = elapsed_ns(cpu_start, cpu_end);
    free(samples);
    if (status != G_OK) return status;
    *frame = encoded.data;
    *frame_size = encoded.size;
    return G_OK;
}

int bb_gorilla_encode(const int64_t *timestamps, const uint64_t *values, size_t count,
                      size_t split, size_t *prefix_size, uint8_t **frame, size_t *frame_size,
                      uint64_t *wall_ns, uint64_t *cpu_ns, uint64_t *layout_wall_ns,
                      uint64_t *layout_cpu_ns, size_t *layout_allocated_bytes) {
    return encode(NULL, 0, timestamps, values, count, split, prefix_size,
                  frame, frame_size, wall_ns, cpu_ns, layout_wall_ns, layout_cpu_ns, layout_allocated_bytes);
}

int bb_gorilla_append_saved(const uint8_t *prior, size_t prior_bytes,
                           const int64_t *timestamps, const uint64_t *values, size_t count,
                           uint8_t **frame, size_t *frame_size,
                           uint64_t *wall_ns, uint64_t *cpu_ns, uint64_t *layout_wall_ns,
                           uint64_t *layout_cpu_ns, size_t *layout_allocated_bytes) {
    size_t unused_prefix_size;
    if (!prior || prior_bytes < 2) return G_TRUNCATED;
    return encode(prior, prior_bytes, timestamps, values, count, 0, &unused_prefix_size,
                  frame, frame_size, wall_ns, cpu_ns, layout_wall_ns, layout_cpu_ns, layout_allocated_bytes);
}

int bb_gorilla_decode(const uint8_t *frame, size_t frame_size, size_t count,
                      uint8_t **timestamps, uint8_t **values,
                      uint64_t *wall_ns, uint64_t *cpu_ns,
                      uint64_t *layout_wall_ns, uint64_t *layout_cpu_ns,
                      size_t *layout_allocated_bytes) {
    if (!frame || !timestamps || !values || !wall_ns || !cpu_ns ||
        !layout_wall_ns || !layout_cpu_ns || !layout_allocated_bytes) return G_INVALID;
    g_array decoded = {0};
    struct timespec wall_start, wall_end, cpu_start, cpu_end;
    clock_gettime(CLOCK_MONOTONIC, &wall_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    g_status status = g_decompress(frame, frame_size, count, &decoded);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &wall_end);
    *wall_ns = elapsed_ns(wall_start, wall_end);
    *cpu_ns = elapsed_ns(cpu_start, cpu_end);
    if (status != G_OK) return status;
    if (decoded.count != count || count > SIZE_MAX / 8) {
        g_free(decoded.data); return G_CORRUPT;
    }
    struct timespec layout_start, layout_end;
    clock_gettime(CLOCK_MONOTONIC, &layout_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    uint8_t *ts = count ? malloc(count * 8) : NULL;
    uint8_t *vs = count ? malloc(count * 8) : NULL;
    if (count && (!ts || !vs)) {
        free(ts); free(vs); g_free(decoded.data); return G_NOMEM;
    }
    for (size_t i = 0; i < count; ++i) {
        memcpy(ts + i * 8, &decoded.data[i].timestamp, 8);
        memcpy(vs + i * 8, &decoded.data[i].bits, 8);
    }
    g_free(decoded.data);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &layout_end);
    *layout_wall_ns = elapsed_ns(layout_start, layout_end);
    *layout_cpu_ns = elapsed_ns(cpu_start, cpu_end);
    *layout_allocated_bytes = count * 16;
    *timestamps = ts;
    *values = vs;
    return G_OK;
}

void bb_gorilla_free(void *pointer) { free(pointer); }
void bb_gorilla_buffer_free(void *pointer) { g_free(pointer); }
