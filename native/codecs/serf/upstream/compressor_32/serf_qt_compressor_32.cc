#include <stdexcept>
#include "compressor_32/serf_qt_compressor_32.h"

SerfQtCompressor32::SerfQtCompressor32(int block_size, float max_diff): kBlockSize(block_size),
kMaxDiff(max_diff * 0.99f) {
  if (block_size <= 0 || block_size > 65535 || !std::isfinite(kMaxDiff) || kMaxDiff <= 0 || !std::isfinite(2 * kMaxDiff)) throw std::invalid_argument("invalid Qt block size/epsilon");
  output_bit_stream_ = std::make_unique<OutputBitStream>(2 * kBlockSize * 8);
}

void SerfQtCompressor32::AddValue(float v) {
  if (first_) {
    first_ = false;
    compressed_size_in_bits_ += output_bit_stream_->WriteInt(kBlockSize, 16);
    compressed_size_in_bits_ += output_bit_stream_->WriteInt(Float::FloatToIntBits(kMaxDiff), 32);
  }
  auto rounded = std::round((v - pre_value_) / (2 * kMaxDiff));
  // Guard float-to-integer conversion and signed63-bit Gamma domain.
  if (!std::isfinite(rounded) || rounded <= -4611686018427387904.0 || rounded >= 4611686018427387904.0) throw std::range_error("Qt quantized integer exceeds supported Gamma range");
  long q = static_cast<long>(rounded);
  float recover_value = pre_value_ + 2 * kMaxDiff * static_cast<float>(q);
  if (!std::isfinite(recover_value)) throw std::range_error("Qt reconstruction overflow");
  compressed_size_in_bits_ += EliasGammaCodec::Encode(ZigZagCodec::Encode(static_cast<int64_t>(q)) + 1,
                                                      output_bit_stream_.get());
  pre_value_ = recover_value;
}

const Array<uint8_t> &SerfQtCompressor32::compressed_bytes() const {
  return compressed_bytes_;
}

void SerfQtCompressor32::Close() {
  output_bit_stream_->Flush();
  compressed_bytes_ = output_bit_stream_->GetBuffer(std::ceil(compressed_size_in_bits_ / 8.0));
  output_bit_stream_->Refresh();
  first_ = true;
  pre_value_ = 2;
  stored_compressed_size_in_bits_ = compressed_size_in_bits_;
  compressed_size_in_bits_ = 0;
}

long SerfQtCompressor32::stored_compressed_size_in_bits() const {
    return stored_compressed_size_in_bits_;
}