#include <stdexcept>
#include "decompressor_32/serf_qt_decompressor_32.h"

std::vector<float> SerfQtDecompressor32::Decompress(const uint8_t* bytes, size_t length) {
  input_bit_stream_->SetBuffer(bytes, length);
  block_size_ = input_bit_stream_->ReadInt(16);
  max_diff_ = Float::IntBitsToFloat(input_bit_stream_->ReadInt(32));
  if (block_size_ <= 0 || !std::isfinite(max_diff_) || max_diff_ <= 0 || !std::isfinite(2 * max_diff_)) throw std::runtime_error("invalid Qt header");
  pre_value_ = 2;
  std::vector<float> decompressedValueList;
  decompressedValueList.reserve(block_size_);
  while (block_size_--) decompressedValueList.emplace_back(NextValue());
  return decompressedValueList;
}

float SerfQtDecompressor32::NextValue() {
  int64_t decodeValue = ZigZagCodec::Decode(EliasGammaCodec::Decode(input_bit_stream_.get()) - 1);
  float recoverValue = pre_value_ + 2 * max_diff_ * static_cast<float>(decodeValue);
  if (!std::isfinite(recoverValue)) throw std::range_error("Qt reconstruction overflow");
  pre_value_ = recoverValue;
  return recoverValue;
}
