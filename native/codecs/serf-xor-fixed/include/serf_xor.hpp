#ifndef SERF_XOR_FIXED_HPP
#define SERF_XOR_FIXED_HPP
#include <cstddef>
#include <cstdint>
#include <memory>
#include <vector>
namespace serf_xor {
struct Config {
  unsigned width=64;
  double epsilon=0.001;
  unsigned window=4096;
  long adjustment=0; // XOR64 only; external stream parameter, normally0
};
struct Encoded {std::vector<uint8_t> bytes;uint64_t bits=0;};
// Original numerical profile; float32 epsilon is converted to float normally.
// Retains upstream numerical error limitations; no stricter error guarantee.
// Separate encoder/decoder per column; XOR state persists across blocks.
// A stream must be discarded after any exception. No NaN/Infinity input.
class Codec {
 public:
  explicit Codec(Config);
  ~Codec();
  Codec(Codec&&) noexcept;
  Codec& operator=(Codec&&) noexcept;
  void begin_block(size_t count);void add(float);void add(double);
  void append(const float*,size_t);void append(const double*,size_t);
  Encoded finish_block();void reset();size_t pending_values()const;
  Config configuration()const; // normal f32 epsilon conversion, not quality rounding
  Encoded encode(const float*,size_t count);
  Encoded encode(const double*,size_t count);
  std::vector<float> decode_f32(const uint8_t*,size_t bytes,size_t limit=65535);
  std::vector<double> decode_f64(const uint8_t*,size_t bytes,size_t limit=65535);
 private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};
}
#endif
