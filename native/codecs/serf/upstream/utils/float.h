#ifndef SERF_FLOAT_H
#define SERF_FLOAT_H

#include <cstdint>
#include <cstring>
#include <limits>

class Float {
 public:
  static constexpr float kNan = std::numeric_limits<float>::quiet_NaN();

  static inline uint32_t FloatToIntBits(float value) {
    uint32_t result; std::memcpy(&result, &value, sizeof result); return result;
  }

  static inline float IntBitsToFloat(uint32_t bits) {
    float result; std::memcpy(&result, &bits, sizeof result); return result;
  }
};

#endif  // SERF_FLOAT_H
