#ifndef SERF_INPUT_BIT_STREAM_H
#define SERF_INPUT_BIT_STREAM_H
#include <cstdint>
#include <vector>
#include <cstddef>
#include <stdexcept>
class InputBitStream {
 public:
  InputBitStream() = default;
  InputBitStream(uint8_t* p, size_t n) { Set(p,n); }
  uint64_t ReadLong(size_t n);
  uint32_t ReadInt(size_t n) { if(n>32) throw std::runtime_error("invalid 32-bit span"); return static_cast<uint32_t>(ReadLong(n)); }
  uint32_t ReadBit() { return ReadInt(1); }
  void SetBuffer(const uint8_t* p, size_t n) { Set(p,n); }
 private:
  void Set(const uint8_t*,size_t);
  uint32_t ReadPart(size_t);
  std::vector<uint32_t> words_;
  size_t bits_left_=0, cursor_=0;
  uint64_t buffer_=0;
  unsigned filled_=0;
};
#endif
