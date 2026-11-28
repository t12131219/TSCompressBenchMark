#include "elias_gamma_codec.h"

#include <stdexcept>

int EliasGammaCodec::Encode(int64_t number, OutputBitStream *output_bit_stream_ptr) {
  if (number <= 0) throw std::range_error("invalid Serf Gamma integer");
  if (static_cast<uint64_t>(number) > UINT32_MAX) {
    // Floating log2 can round to the next integer for wide symbols near a power of two.
    const int n = 63 - __builtin_clzll(static_cast<uint64_t>(number));
    output_bit_stream_ptr->WriteLong(0, n);
    output_bit_stream_ptr->WriteLong(static_cast<uint64_t>(number), n + 1);
    return 2 * n + 1;
  }
  int compressed_size_in_bits = 0;
  int n;
  if (number <= 16) {
    n = std::floor(kLog2Table[number]);
  } else {
    n = std::floor(std::log2(number));
  }
  compressed_size_in_bits += output_bit_stream_ptr->WriteInt(0, n);
  compressed_size_in_bits += output_bit_stream_ptr->WriteInt(number, n + 1);
  return compressed_size_in_bits;
}

int64_t EliasGammaCodec::Decode(InputBitStream *input_bit_stream_ptr) {
  int n = 0;
  while (!input_bit_stream_ptr->ReadBit()) {
    if (++n > 62) throw std::range_error("invalid gamma prefix");
  }
  if (n == 0) return 1;
  if (n <= 31) return (uint32_t(1) << n) | input_bit_stream_ptr->ReadInt(n);
  return static_cast<int64_t>((uint64_t(1) << n) | input_bit_stream_ptr->ReadLong(n));
}
