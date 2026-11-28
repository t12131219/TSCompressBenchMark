#ifndef SERF_DOUBLE_H
#define SERF_DOUBLE_H

#include <cstdint>
#include <cstring>
#include <limits>

class Double {
 public:
  static constexpr double kNan = std::numeric_limits<double>::quiet_NaN();

  static inline uint64_t DoubleToLongBits(double value) {
    uint64_t result; std::memcpy(&result, &value, sizeof result); return result;
  }

  static inline double LongBitsToDouble(uint64_t bits) {
    double result; std::memcpy(&result, &bits, sizeof result); return result;
  }
};

#endif  // SERF_DOUBLE_H
