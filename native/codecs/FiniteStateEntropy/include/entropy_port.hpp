#pragma once
#include <cstddef>
#include <cstdint>
#include <vector>
#include <memory>
#include <time.h>

namespace entropy_port {
using Bytes = std::vector<std::uint8_t>;
enum class Algorithm : unsigned { FSE = 1, Huff = 2, Zlibh = 3, FseU16 = 4 };
constexpr std::size_t block_size = 32768;
constexpr std::size_t max_message = 256 * 1024 * 1024;
struct Options {
    unsigned max_symbol = 255;
    unsigned table_log = 0; // 0 = frozen upstream default; effective log can be smaller
    unsigned huffman_streams = 4;
};
struct Timing { std::uint64_t wall = 0, cpu = 0; };
inline std::uint64_t nanoseconds(clockid_t id) {
    timespec t{};
    clock_gettime(id, &t);
    return std::uint64_t(t.tv_sec) * 1000000000 + t.tv_nsec;
}
struct Clock {
    Timing& target;
    std::uint64_t cpu = nanoseconds(CLOCK_THREAD_CPUTIME_ID);
    std::uint64_t wall = nanoseconds(CLOCK_MONOTONIC);
    ~Clock() {
        target.wall += nanoseconds(CLOCK_MONOTONIC) - wall;
        target.cpu += nanoseconds(CLOCK_THREAD_CPUTIME_ID) - cpu;
    }
};
struct FrameMeasurement {
    Timing codec, framing, initialize, layout;
    std::size_t payload_bytes = 0, capacity = 0, blocks = 0, layout_bytes = 0, layout_calls = 0;
};
const char* cpu_backend();
// Stateless independent blocks. Storage may be reused; history is never shared.
class Codec {
public:
    explicit Codec(Algorithm algorithm);
    Codec(Algorithm algorithm, Options options);
    Options options() const { return options_; }
    void encode(const std::uint8_t* input, std::size_t size, Bytes& output, FrameMeasurement& sample);
    void decode(const std::uint8_t* input, std::size_t size, Bytes& output, FrameMeasurement& sample);
    // Valid block API for the standalone codec-only measurement.
    std::size_t encode_block(const std::uint8_t*, std::size_t, unsigned& mode, FrameMeasurement&);
    void decode_block(const std::uint8_t*, std::size_t, std::uint8_t*, std::size_t, unsigned mode, FrameMeasurement&);
    const Bytes& scratch() const { return scratch_; }
private:
    Algorithm algorithm_;
    Options options_;
    Bytes scratch_;
    std::vector<std::uint16_t> symbols_;
};
// Explicit model profile: a frozen native entropy table, transmitted once,
// then independent blocks. Model and each block are separate serialized Bytes.
// Training uses the observed byte histogram. The model covers its observed symbols.
// No dependency on an external language, database or implicit training state.
struct TrainingMeasurement {
    Timing fit, serialize;
    std::size_t capacity = 0;
};
Bytes train_table(Algorithm, const std::uint8_t*, std::size_t, unsigned, unsigned, TrainingMeasurement&);
class TableCodec {
public:
    explicit TableCodec(const Bytes& model);
    ~TableCodec();
    TableCodec(const TableCodec&) = delete;
    TableCodec& operator=(const TableCodec&) = delete;
    const Bytes& model() const;
    unsigned effective_table_log() const;
    unsigned huffman_streams() const;
    bool accepts(const std::uint8_t*, std::size_t) const;
    Bytes encode_block(const std::uint8_t*, std::size_t, FrameMeasurement&) const; // 0..32768 bytes, 9 B block header
    Bytes decode_block(const std::uint8_t*, std::size_t, FrameMeasurement&) const; // bounded by block_size
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
// Length/capacity checked, independently implemented canonical Huffman decoder.
std::size_t zlibh_decode_checked(const std::uint8_t*, std::size_t,
                                 std::uint8_t*, std::size_t);
std::uint32_t crc32(const std::uint8_t*, std::size_t);
const char* implementation_id();
}
