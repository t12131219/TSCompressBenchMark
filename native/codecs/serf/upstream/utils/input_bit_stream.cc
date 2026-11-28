#include "utils/input_bit_stream.h"
#include <stdexcept>
void InputBitStream::Set(const uint8_t* p,size_t n) {
  words_.assign((n+3)/4,0);
  for(size_t i=0;i<n;++i) words_[i/4] |= uint32_t(p[i]) << (24-8*(i%4));
  bits_left_=n*8; cursor_=0; buffer_=0; filled_=0;
}
uint32_t InputBitStream::ReadPart(size_t n) {
  if(!n) return 0;
  if(n>32 || n>bits_left_) throw std::runtime_error("truncated Serf stream");
  if(filled_<n) {
    buffer_ |= uint64_t(words_.at(cursor_++)) << (32-filled_);
    filled_+=32;
  }
  uint32_t v=static_cast<uint32_t>(buffer_ >> (64-n));
  buffer_ <<= n; filled_-=n; bits_left_-=n;
  return v;
}
uint64_t InputBitStream::ReadLong(size_t n) {
  if(n>64) throw std::runtime_error("invalid bit width");
  if(n>32) { uint64_t hi=ReadPart(32); return (hi<<(n-32)) | ReadPart(n-32); }
  return ReadPart(n);
}
