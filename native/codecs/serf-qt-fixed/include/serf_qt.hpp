#ifndef SERF_QT_FIXED_HPP
#define SERF_QT_FIXED_HPP
#include <cstddef>
#include <cstdint>
#include <vector>
#include <memory>
namespace serf_qt {
struct Config { unsigned width=64; double epsilon=0.001; };
struct Encoded {std::vector<uint8_t> bytes; uint64_t bits=0;};
// Minimal-fix profile: original float/double quantization and reconstruction.
// This preserves upstream rounding limitations, NOT a strict epsilon guarantee.
// No NaN/Infinity; block count 1..65535. Blocks are independent.
class Codec {
 public:
  explicit Codec(Config);
  Encoded encode(const float*,size_t count) const;
  Encoded encode(const double*,size_t count) const;
  std::vector<float> decode_f32(const uint8_t*,size_t bytes,size_t limit=65535) const;
  std::vector<double> decode_f64(const uint8_t*,size_t bytes,size_t limit=65535) const;
 private:
  Config config_;
};
// Stateful online encoder for one independent Qt block. Native count is declared
// first; each add immediately quantizes/writes. No input-array buffering.
class Encoder {
 struct Impl;std::unique_ptr<Impl>impl_;
public:
 explicit Encoder(Config);~Encoder();Encoder(Encoder&&)noexcept;Encoder&operator=(Encoder&&)noexcept;
 void begin_block(size_t);void add(float);void add(double);
 void append(const float*,size_t);void append(const double*,size_t);
 Encoded finish_block();void reset();size_t pending_values()const;
 Config configuration()const; // effective original .99f/.999 grid epsilon
};
}
#endif
