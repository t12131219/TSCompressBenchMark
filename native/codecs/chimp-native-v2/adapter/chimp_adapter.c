#define _POSIX_C_SOURCE 200809L
#include "chimp.h"
#include <time.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static uint64_t elapsed_ns(struct timespec a, struct timespec b) {
    return (uint64_t)(b.tv_sec - a.tv_sec) * UINT64_C(1000000000) +
           (uint64_t)(b.tv_nsec - a.tv_nsec);
}

static cp_status append_words(cp_encoder *encoder, const uint8_t *input, size_t count, size_t width) {
    for (size_t i = 0; i < count; ++i) {
        cp_status status = cp_encoder_append(encoder, input + i * width, 1);
        if (status) return status;
    }
    return CP_OK;
}

static cp_status compress_incrementally(const uint8_t *input, size_t count, cp_options options,
                                        cp_buffer *out) {
    cp_encoder *encoder = NULL;
    cp_status status = cp_encoder_create(options, count, &encoder);
    if (!status) status = append_words(encoder, input, count, options.width / 8);
    if (!status) status = cp_encoder_finish(encoder, out);
    cp_encoder_destroy(encoder);
    return status;
}

static cp_status read_words(cp_reader *reader, uint8_t *words, size_t count, size_t width) {
    for (size_t i = 0; i <= count; ++i) {
        uint64_t word;
        int present;
        cp_status status = cp_reader_next(reader, &word, &present);
        if (status) return status;
        if (present != (i < count)) return CP_CORRUPT;
        if (present) memcpy(words + i * width, &word, width);
    }
    return CP_OK;
}

static cp_status read_incrementally(const uint8_t *frame, size_t bytes, size_t count, cp_options options,
                                    cp_array *out) {
    cp_reader *reader = NULL;
    cp_status status = cp_reader_open(frame, bytes, options, count, &reader);
    if (status) return status;
    const size_t width = options.width / 8;
    uint8_t *words = count ? malloc(count * width) : NULL;
    status = count && !words ? CP_NOMEM : read_words(reader, words, count, width);
    cp_reader_destroy(reader);
    if (status) free(words);
    else *out = (cp_array){words, count, options};
    return status;
}

int bb_chimp_encode(int algorithm, unsigned width, unsigned window, int incremental,
                    const void *input, size_t count,
                    uint8_t **frame, size_t *frame_size,
                    uint64_t *wall_ns, uint64_t *cpu_ns) {
    cp_options options = {(cp_algorithm)algorithm, width, window};
    cp_buffer output = {0};
    struct timespec wall_start, wall_end, cpu_start, cpu_end;
    clock_gettime(CLOCK_MONOTONIC, &wall_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    cp_status status = incremental ? compress_incrementally(input, count, options, &output)
                                   : cp_compress(input, count, options, &output);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &wall_end);
    *wall_ns = elapsed_ns(wall_start, wall_end);
    *cpu_ns = elapsed_ns(cpu_start, cpu_end);
    if (status != CP_OK) {
        cp_free(output.data);
        return (int)status;
    }
    *frame = output.data;
    *frame_size = output.size;
    return CP_OK;
}

int bb_chimp_decode(int algorithm, unsigned width, unsigned window, int incremental,
                    const uint8_t *frame, size_t frame_size, size_t count,
                    void **output, size_t *output_count,
                    uint64_t *wall_ns, uint64_t *cpu_ns) {
    cp_options options = {(cp_algorithm)algorithm, width, window};
    cp_array decoded = {0};
    struct timespec wall_start, wall_end, cpu_start, cpu_end;
    clock_gettime(CLOCK_MONOTONIC, &wall_start);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    cp_status status = incremental ? read_incrementally(frame, frame_size, count, options, &decoded)
                                   : cp_decompress(frame, frame_size, options, count, &decoded);
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    clock_gettime(CLOCK_MONOTONIC, &wall_end);
    *wall_ns = elapsed_ns(wall_start, wall_end);
    *cpu_ns = elapsed_ns(cpu_start, cpu_end);
    if (status != CP_OK) return (int)status;
    *output = decoded.data;
    *output_count = decoded.count;
    return CP_OK;
}

void bb_chimp_free(void *pointer) { cp_free(pointer); }
