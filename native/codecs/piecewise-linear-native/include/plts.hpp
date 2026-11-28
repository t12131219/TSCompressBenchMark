#pragma once
#include "plts.h"
#include <stdexcept>
#include <string>
#include <vector>
namespace plts {
inline std::vector<uint8_t> encode(const std::vector<double>& x, pl_config c) {
    pl_blob b{};
    int e=pl_cpp_encode(x.data(),x.size(),&c,&b);
    if(e) throw std::runtime_error("pl_cpp_encode: "+std::to_string(e));
    struct Guard { void *p; ~Guard(){pl_free(p);} } guard{b.data};
    return {b.data,b.data+b.bytes};
}
inline std::vector<double> decode(const std::vector<uint8_t>& b,size_t count) {
    if(count>256) throw std::length_error("plts block count exceeds 256");
    std::vector<double> x(count); size_t got=0;
    if(pl_decode(b.data(),b.size(),x.data(),x.size(),count,&got))
        throw std::runtime_error("pl_decode");
    x.resize(got); return x;
}
}

namespace plts {
inline std::vector<uint8_t> encode_ex(const std::vector<double>& y,pl_config c,
 const std::vector<double>*axis=nullptr,size_t work_limit=256u<<20){
 if(axis&&axis->size()!=y.size())throw std::invalid_argument("axis length");
 double empty_axis=0;
 pl_blob b{};int rc=pl_cpp_encode_ex(axis?(axis->empty()?&empty_axis:axis->data()):nullptr,y.data(),y.size(),&c,work_limit,&b);
 if(rc)throw std::runtime_error("pl_cpp_encode_ex: "+std::to_string(rc));
 struct Guard{void*p;~Guard(){pl_free(p);}}g{b.data};return {b.data,b.data+b.bytes};
}
inline std::vector<double> decode_ex(const std::vector<uint8_t>&b,size_t count,bool axis=false){
 if(count>65535)throw std::length_error("u16 endpoint range");std::vector<double>y(count);size_t got=0;
 int rc=axis?pl_axis_ex(b.data(),b.size(),y.data(),count,count,&got):pl_decode_ex(b.data(),b.size(),y.data(),count,count,&got);
 if(rc)throw std::runtime_error("pl_decode_ex: "+std::to_string(rc));y.resize(got);return y;
}
}
