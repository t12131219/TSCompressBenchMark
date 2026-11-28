#ifndef SERF_ZIG_ZAG_CODEC_H
#define SERF_ZIG_ZAG_CODEC_H
#include <cstdint>
class ZigZagCodec {
 public:
  static int64_t Encode(int64_t v) { return static_cast<int64_t>((uint64_t(v)<<1) ^ uint64_t(-(v<0))); }
  static int64_t Decode(int64_t v) { return static_cast<int64_t>((uint64_t(v)>>1) ^ uint64_t(-(v&1))); }
};
#endif
