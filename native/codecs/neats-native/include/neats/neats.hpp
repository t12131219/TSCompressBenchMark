#pragma once
#include <cstdint>
#include <array>
#include <span>
#include <memory>
#include <vector>
#include "neats.h"

namespace neats {
#ifndef NTS_EXPORT
#define NTS_EXPORT __attribute__((visibility("default")))
#endif
enum class Algorithm : uint8_t { NeaTS = 1, LeaTS = 2 };
enum class DecodeBackend : uint8_t { Scalar=0, SIMD=1 };
struct Configuration {
 Algorithm algorithm=Algorithm::NeaTS;
 uint8_t max_bpc=32;
 uint8_t coefficient_bits=64; // 32: NeaTS uses float/double, LeaTS uses float/float
 bool model_cost_only=false; // upstream NeaTS DP weight flag, residuals retained
};
struct Execution { DecodeBackend backend; uint32_t lanes; uint64_t native_calls; };
// Contiguous int64 input. NeaTS receives the series after its minimum shift;
// LeaTS receives the original integers. Model precision can cause recovery error.
NTS_EXPORT std::vector<uint8_t> compress_integers(std::span<const int64_t>,Configuration);
/* Owns fully validated, loaded core indices. Construction includes full schema
 * validation/loading, queries below do not repeat that cost or decode the column.
 * Instance is not concurrent; independent instances can run concurrently. */
class NTS_EXPORT Loaded {
 struct Impl;std::unique_ptr<Impl> p;
public:
 explicit Loaded(std::span<const uint8_t>,uint64_t max_values=100000000);
 ~Loaded();Loaded(Loaded&&) noexcept;Loaded& operator=(Loaded&&) noexcept;
 Loaded(const Loaded&)=delete;Loaded& operator=(const Loaded&)=delete;
 uint64_t size() const;Configuration configuration() const;
 std::vector<int64_t> decode_integers(DecodeBackend=DecodeBackend::Scalar);
 std::vector<int64_t> access_integers(std::span<const uint32_t>);
 std::vector<int64_t> range_integers(uint32_t begin,uint32_t end,DecodeBackend=DecodeBackend::Scalar);
 Execution last_execution() const;
 std::array<uint64_t,4> model_counts() const;
};
}
