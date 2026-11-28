#include <stdexcept>
#include "decompressor_32/serf_xor_decompressor_32.h"

std::vector<float> SerfXORDecompressor32::Decompress(const uint8_t* bytes, size_t length, size_t max_values) {
  input_bit_stream_->SetBuffer(bytes, length);
  UpdatePositionsIfNeeded();
  std::vector<float> values;
  values.reserve(1000);
  uint32_t value;
  while (SERF_LIKELY((value = ReadValue()) != Float::FloatToIntBits(Float::kNan))) {
    if (values.size() >= max_values) throw std::runtime_error("XOR output limit exceeded");
    values.emplace_back(Float::IntBitsToFloat(value));
    stored_val_ = value;
  }
  return values;
}

uint32_t SerfXORDecompressor32::ReadValue() {
  uint32_t value = stored_val_;
  int center_bits;
  if (SERF_UNLIKELY(input_bit_stream_->ReadInt(1) == 1)) {
    // case 1
    if (stored_leading_zeros_ < 0 || stored_leading_zeros_ >= 32 || stored_trailing_zeros_ < 0 || stored_trailing_zeros_ >= 32) throw std::runtime_error("invalid XOR cache");
    center_bits = 32 - stored_leading_zeros_ - stored_trailing_zeros_;

    if (center_bits <= 0 || center_bits > 32) throw std::runtime_error("invalid XOR span");
    value = input_bit_stream_->ReadInt(center_bits) << stored_trailing_zeros_;
    value = stored_val_ ^ value;
  } else if (SERF_LIKELY(input_bit_stream_->ReadInt(1) == 0)) {
    // case 00
    int lead_and_trail =
        static_cast<int>(input_bit_stream_->ReadInt(leading_bits_per_value_ + trailing_bits_per_value_));
    int lead = lead_and_trail >> trailing_bits_per_value_;
    int trail = ~(0xffffU << trailing_bits_per_value_) & lead_and_trail;
    if (lead >= leading_representation_.length() || trail >= trailing_representation_.length()) throw std::runtime_error("invalid XOR category");
    stored_leading_zeros_ = leading_representation_[lead];
    stored_trailing_zeros_ = trailing_representation_[trail];
    if (stored_leading_zeros_ < 0 || stored_leading_zeros_ >= 32 || stored_trailing_zeros_ < 0 || stored_trailing_zeros_ >= 32) throw std::runtime_error("invalid XOR cache");
    center_bits = 32 - stored_leading_zeros_ - stored_trailing_zeros_;

    if (center_bits <= 0 || center_bits > 32) throw std::runtime_error("invalid XOR span");
    value = input_bit_stream_->ReadInt(center_bits) << stored_trailing_zeros_;
    value = stored_val_ ^ value;
  }
  return value;
}

void SerfXORDecompressor32::UpdatePositionsIfNeeded() {
  if (SERF_UNLIKELY(input_bit_stream_->ReadBit())) {
    UpdateLeadingRepresentation();
    UpdateTrailingRepresentation();
  }
}

void SerfXORDecompressor32::UpdateLeadingRepresentation() {
  int num = static_cast<int>(input_bit_stream_->ReadInt(4));
  num = look_up_table[num];
  leading_bits_per_value_ = PostOfficeSolver32::kPositionLength2Bits[num];
  leading_representation_ = Array<int>(num);
  for (int i = 0; i < num; i++) {
    leading_representation_[i] = static_cast<int>(input_bit_stream_->ReadInt(5));
    if (leading_representation_[i] >= 32 || (i && leading_representation_[i] <= leading_representation_[i-1]) || (!i && leading_representation_[i])) throw std::runtime_error("invalid XOR table");
  }
}

void SerfXORDecompressor32::UpdateTrailingRepresentation() {
  int num = static_cast<int>(input_bit_stream_->ReadInt(4));
  num = look_up_table[num];
  trailing_bits_per_value_ = PostOfficeSolver32::kPositionLength2Bits[num];
  trailing_representation_ = Array<int>(num);
  for (int i = 0; i < num; i++) {
    trailing_representation_[i] = static_cast<int>(input_bit_stream_->ReadInt(5));
    if (trailing_representation_[i] >= 32 || (i && trailing_representation_[i] <= trailing_representation_[i-1]) || (!i && trailing_representation_[i])) throw std::runtime_error("invalid XOR table");
  }
}
