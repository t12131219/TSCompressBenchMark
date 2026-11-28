#include <stdexcept>
#include "decompressor/serf_qt_decompressor.h"

std::vector<double> SerfQtDecompressor::Decompress(const uint8_t* bytes, size_t length) {
  input_bit_stream_->SetBuffer(bytes, length);
  block_size_ = input_bit_stream_->ReadInt(16);
  max_diff_ = Double::LongBitsToDouble(input_bit_stream_->ReadLong(64));
  if (block_size_ <= 0 || !std::isfinite(max_diff_) || max_diff_ <= 0 || !std::isfinite(2 * max_diff_)) throw std::runtime_error("invalid Qt header");
  pre_value_ = 2;
  std::vector<double> decompressed_value_list;
  decompressed_value_list.reserve(block_size_);
  while (block_size_--) decompressed_value_list.emplace_back(NextValue());
  return decompressed_value_list;
}

double SerfQtDecompressor::NextValue() {
  int64_t decodeValue = ZigZagCodec::Decode(EliasGammaCodec::Decode(input_bit_stream_.get()) - 1);
  double recoverValue = pre_value_ + 2 * max_diff_ * static_cast<double>(decodeValue);
  if (!std::isfinite(recoverValue)) throw std::range_error("Qt reconstruction overflow");
  pre_value_ = recoverValue;
  return recoverValue;
}
