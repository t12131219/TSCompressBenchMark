#include "sprintz_native.h"
#include "sf_codec.hpp"
#include <chrono>
#include <cstring>
#include <ctime>
#include <exception>
#include <stdexcept>
#include <algorithm>

namespace {
using Clock = std::chrono::steady_clock;
uint64_t thread_ns() {
    timespec t{};
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
    return uint64_t(t.tv_sec) * 1000000000 + uint64_t(t.tv_nsec);
}
constexpr size_t default_limit = 64 * 1024;
constexpr size_t max_limit = 16 * 1024 * 1024;

bool valid(int width, int algorithm, int path, size_t dimensions, size_t n) {
    return (width == 8 || width == 16) && algorithm >= 0 && algorithm <= 3 &&
           path >= 0 && path <= 2 && (algorithm < 2 || path == 0) && dimensions >= 1 && dimensions <= 128 &&
           (path != 2 || dimensions <= (width == 8 ? 4 : 2)) &&
           n != 0 && n <= (path == 0 ? max_limit : default_limit) && n % (dimensions * (width / 8)) == 0;
}
void record(sprintz_timing &timing, Clock::time_point start, uint64_t cpu) {
    const auto end = Clock::now();
    timing.cpu_ns = thread_ns() - cpu;
    timing.wall_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(end - start).count();
}
}

extern "C" int sprintz_supported() { return sf::supported(); }

extern "C" size_t sprintz_bound(size_t raw_bytes) {
    return raw_bytes && raw_bytes <= max_limit ? raw_bytes * 4 + 1024 : 0;
}

extern "C" int sprintz_encode(int width, int algorithm, int path, size_t dimensions,
                              const void *raw, size_t raw_bytes, void *out,
                              size_t capacity, size_t *written, sprintz_measurements *measurements) {
    if (!written || !measurements || !raw || !out || !valid(width, algorithm, path, dimensions, raw_bytes))
        return -1;
    *written = 0;
    try {
        const auto workspace_cpu = thread_ns();
        const auto workspace_start = Clock::now();
        sf::Codec codec({algorithm, width, static_cast<int>(dimensions), path}, std::max(default_limit, raw_bytes));
        record(measurements->workspace, workspace_start, workspace_cpu);
        measurements->workspace_bytes = codec.workspace_capacity();
        const auto prep_cpu = thread_ns();
        const auto prep_start = Clock::now();
        codec.prepare_encode(static_cast<const uint8_t *>(raw), raw_bytes);
        record(measurements->input_prepare, prep_start, prep_cpu);
        const auto cpu = thread_ns();
        const auto start = Clock::now();
        auto bytes = codec.encode(raw_bytes);
        record(measurements->codec, start, cpu);
        if (bytes.size > capacity) return -2;
        const auto copy_cpu = thread_ns();
        const auto copy_start = Clock::now();
        std::memcpy(out, bytes.data, bytes.size);
        record(measurements->output_copy, copy_start, copy_cpu);
        *written = bytes.size;
        return 0;
    } catch (const std::length_error &) { return -4; }
      catch (const std::exception &) { return -3; }
}

extern "C" int sprintz_decode(int width, int algorithm, int path, size_t dimensions,
                              const void *wire, size_t wire_bytes, void *out,
                              size_t raw_bytes, sprintz_measurements *measurements) {
    if (!measurements || !wire || !out || !wire_bytes || !valid(width, algorithm, path, dimensions, raw_bytes))
        return -1;
    try {
        const auto workspace_cpu = thread_ns();
        const auto workspace_start = Clock::now();
        sf::Codec codec({algorithm, width, static_cast<int>(dimensions), path}, std::max(default_limit, raw_bytes));
        record(measurements->workspace, workspace_start, workspace_cpu);
        measurements->workspace_bytes = codec.workspace_capacity();
        const auto prep_cpu = thread_ns();
        const auto prep_start = Clock::now();
        codec.prepare_decode(static_cast<const uint8_t *>(wire), wire_bytes, raw_bytes);
        record(measurements->input_prepare, prep_start, prep_cpu);
        const auto cpu = thread_ns();
        const auto start = Clock::now();
        auto bytes = codec.decode(wire_bytes, raw_bytes);
        record(measurements->codec, start, cpu);
        if (bytes.size != raw_bytes) return -3;
        const auto copy_cpu = thread_ns();
        const auto copy_start = Clock::now();
        std::memcpy(out, bytes.data, raw_bytes);
        record(measurements->output_copy, copy_start, copy_cpu);
        return 0;
    } catch (const std::exception &) { return -3; }
}

extern "C" int sprintz_query(int width, int algorithm, int path, size_t dimensions,
                             const void *wire, size_t wire_bytes, size_t raw_bytes,
                             int32_t *sums, uint32_t *maxima,
                             sprintz_measurements *measurements) {
    if (!wire || !wire_bytes || !sums || !maxima ||
        !measurements || !valid(width, algorithm, path, dimensions, raw_bytes)) return -1;
    try {
        const auto workspace_cpu = thread_ns();
        const auto workspace_start = Clock::now();
        sf::Codec codec({algorithm, width, static_cast<int>(dimensions), path}, std::max(default_limit, raw_bytes));
        record(measurements->workspace, workspace_start, workspace_cpu);
        measurements->workspace_bytes = codec.workspace_capacity();
        const auto cpu = thread_ns();
        const auto start = Clock::now();
        auto result = codec.query(static_cast<const uint8_t *>(wire), wire_bytes, raw_bytes);
        record(measurements->codec, start, cpu);
        const auto copy_cpu = thread_ns();
        const auto copy_start = Clock::now();
        std::memcpy(sums, result.sum.data(), dimensions * sizeof(*sums));
        std::memcpy(maxima, result.max.data(), dimensions * sizeof(*maxima));
        record(measurements->output_copy, copy_start, copy_cpu);
        return 0;
    } catch (const std::exception &) { return -3; }
}
