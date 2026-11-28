#ifndef SPLINEOP_NATIVE_HPP
#define SPLINEOP_NATIVE_HPP
#include "splineop.h"
#include <stdexcept>
#include <string>
#include <vector>
namespace splineop {
inline std::vector<uint8_t>
encode(const std::vector<double> &x,
       sp_options options = sp_defaults(SP_PENALIZED)) {
  if (x.empty() || x.size() > 1024)
    throw std::invalid_argument("SplineOP needs 1..1024 finite values");
  std::vector<uint8_t> frame(sp_bound(x.size()));
  size_t used = 0;
  int rc = sp_c_encode(x.data(), x.size(), &options, frame.data(),
                         frame.size(), &used);
  if (rc)
    throw std::runtime_error("SplineOP encode failed: " + std::to_string(rc));
  frame.resize(used);
  return frame;
}
inline std::vector<double> decode(const std::vector<uint8_t> &frame) {
  std::vector<double> x(1024);
  size_t used = 0;
  int rc = sp_c_decode(frame.data(), frame.size(), x.data(), x.size(), &used);
  if (rc)
    throw std::runtime_error("SplineOP decode failed: " + std::to_string(rc));
  x.resize(used);
  return x;
}
inline std::vector<uint8_t> encode_ex(const std::vector<double>&y,sp_options o,sp_controls c=sp_control_defaults()){
 size_t bound=sp_bound_ex(y.size());if(!bound)throw std::invalid_argument("extended SplineOP count");std::vector<uint8_t>b(bound);size_t used=0;
 int rc=sp_c_encode_ex(y.data(),y.size(),&o,&c,b.data(),b.size(),&used);if(rc)throw std::runtime_error("SplineOP ex: "+std::to_string(rc));b.resize(used);return b;
}
inline std::vector<double>decode_ex(const std::vector<uint8_t>&b,size_t max_values=65535){
 if(b.size()<32)throw std::invalid_argument("SPO1 header");uint32_t n=0;for(int i=0;i<4;i++)n|=uint32_t(b[8+i])<<(8*i);
 if(!n||n>65535||n>max_values)throw std::invalid_argument("SPO1 count quota");std::vector<double>out(n);size_t used=0;
 if(sp_decode_ex(b.data(),b.size(),out.data(),out.size(),max_values,&used))throw std::runtime_error("SplineOP decode_ex");out.resize(used);return out;
}
} // namespace splineop
#endif
