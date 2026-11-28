#include <stdexcept>
#include "serf_xor_decompressor.h"

std::vector<double> SerfXORDecompressor::Decompress(const uint8_t* bytes, size_t length, size_t max_values) {
  input_bit_stream_.SetBuffer(bytes, length);
  UpdatePositionsIfNeeded();
  std::vector<double> values; values.reserve(1000);
  uint64_t value;
  while (SERF_LIKELY((value = ReadValue()) != Double::DoubleToLongBits(Double::kNan))) {
    if (values.size() >= max_values) throw std::runtime_error("XOR output limit exceeded");
    values.emplace_back(Double::LongBitsToDouble(value) - static_cast<double>(adjust_digit_));
    stored_val_ = value;
  }
  return values;
}

uint64_t SerfXORDecompressor::ReadValue() {
  uint64_t value = stored_val_;
  int center_bits;
  if (SERF_UNLIKELY(input_bit_stream_.ReadInt(1) == 1)) {
    // case 1
    if (stored_leading_zeros_ < 0 || stored_leading_zeros_ >= 64 || stored_trailing_zeros_ < 0 || stored_trailing_zeros_ >= 64) throw std::runtime_error("invalid XOR cache");
    center_bits = 64 - stored_leading_zeros_ - stored_trailing_zeros_;

    if (center_bits <= 0 || center_bits > 64) throw std::runtime_error("invalid XOR span");
    value = input_bit_stream_.ReadLong(center_bits) << stored_trailing_zeros_;
    value = stored_val_ ^ value;
  } else if (SERF_LIKELY(input_bit_stream_.ReadInt(1) == 0)) {
    // case 00
    int lead_and_trail =
        static_cast<int>(input_bit_stream_.ReadInt(leading_bits_per_value_ + trailing_bits_per_value_));
    int lead = lead_and_trail >> trailing_bits_per_value_;
    int trail = ~(0xffffffff << trailing_bits_per_value_) & lead_and_trail;
    if (lead >= leading_representation_.length() || trail >= trailing_representation_.length()) throw std::runtime_error("invalid XOR category");
    stored_leading_zeros_ = leading_representation_[lead];
    stored_trailing_zeros_ = trailing_representation_[trail];
    if (stored_leading_zeros_ < 0 || stored_leading_zeros_ >= 64 || stored_trailing_zeros_ < 0 || stored_trailing_zeros_ >= 64) throw std::runtime_error("invalid XOR cache");
    center_bits = 64 - stored_leading_zeros_ - stored_trailing_zeros_;

    if (center_bits <= 0 || center_bits > 64) throw std::runtime_error("invalid XOR span");
    value = input_bit_stream_.ReadLong(center_bits) << stored_trailing_zeros_;
    value = stored_val_ ^ value;
  }
  return value;
}

void SerfXORDecompressor::UpdatePositionsIfNeeded() {
  if (SERF_UNLIKELY(input_bit_stream_.ReadBit())) {
    UpdateLeadingRepresentation();
    UpdateTrailingRepresentation();
  }
}

void SerfXORDecompressor::UpdateLeadingRepresentation() {
  int num = static_cast<int>(input_bit_stream_.ReadInt(5));
  num = branch_less_table[num];
  leading_bits_per_value_ = PostOfficeSolver::kPositionLength2Bits[num];
  leading_representation_ = Array<int>(num);
  for (int i = 0; i < num; i++) {
    leading_representation_[i] = static_cast<int>(input_bit_stream_.ReadInt(6));
    if (leading_representation_[i] >= 64 || (i && leading_representation_[i] <= leading_representation_[i-1]) || (!i && leading_representation_[i])) throw std::runtime_error("invalid XOR table");
  }
}

void SerfXORDecompressor::UpdateTrailingRepresentation() {
  int num = static_cast<int>(input_bit_stream_.ReadInt(5));
  num = branch_less_table[num];
  trailing_bits_per_value_ = PostOfficeSolver::kPositionLength2Bits[num];
  trailing_representation_ = Array<int>(num);
  for (int i = 0; i < num; i++) {
    trailing_representation_[i] = static_cast<int>(input_bit_stream_.ReadInt(6));
    if (trailing_representation_[i] >= 64 || (i && trailing_representation_[i] <= trailing_representation_[i-1]) || (!i && trailing_representation_[i])) throw std::runtime_error("invalid XOR table");
  }
}
