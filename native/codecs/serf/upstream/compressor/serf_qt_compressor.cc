#include <stdexcept>
#include "compressor/serf_qt_compressor.h"

SerfQtCompressor::SerfQtCompressor(int block_size, double max_diff) :kBlockSize(block_size), kMaxDiff(max_diff * 0.999) {
  if (block_size <= 0 || block_size > 65535 || !std::isfinite(kMaxDiff) || kMaxDiff <= 0 || !std::isfinite(2 * kMaxDiff)) throw std::invalid_argument("invalid Qt block size/epsilon");
  output_bit_stream_ = std::make_unique<OutputBitStream>(2 * block_size * 8);
}

void SerfQtCompressor::AddValue(double v) {
  if (first_) {
    first_ = false;
    compressed_size_in_bits_ += output_bit_stream_->WriteInt(kBlockSize, 16);
    compressed_size_in_bits_ += output_bit_stream_->WriteLong(Double::DoubleToLongBits(kMaxDiff), 64);
  }
  auto rounded = std::round((v - pre_value_) / (2 * kMaxDiff));
  // Guard float-to-integer conversion and signed63-bit Gamma domain.
  if (!std::isfinite(rounded) || rounded <= -4611686018427387904.0 || rounded >= 4611686018427387904.0) throw std::range_error("Qt quantized integer exceeds supported Gamma range");
  long q = static_cast<long>(rounded);
  double recoverValue = pre_value_ + 2 * kMaxDiff * static_cast<double>(q);
  if (!std::isfinite(recoverValue)) throw std::range_error("Qt reconstruction overflow");
  compressed_size_in_bits_ += EliasGammaCodec::Encode(ZigZagCodec::Encode(static_cast<int64_t>(q)) + 1,
                                                      output_bit_stream_.get());
  pre_value_ = recoverValue;
}

const Array<uint8_t> &SerfQtCompressor::compressed_bytes() const {
  return compressed_bytes_;
}

void SerfQtCompressor::Close() {
  output_bit_stream_->Flush();
  compressed_bytes_ = output_bit_stream_->GetBuffer(std::ceil(compressed_size_in_bits_ / 8.0));
  output_bit_stream_->Refresh();
  first_ = true;
  pre_value_ = 2;
  stored_compressed_size_in_bits_ = compressed_size_in_bits_;
  compressed_size_in_bits_ = 0;
}

long SerfQtCompressor::get_compressed_size_in_bits() const {
  return stored_compressed_size_in_bits_;
}
