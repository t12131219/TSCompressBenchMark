#include "serf_xor.hpp"
#include "serf_xor.h"
#include "compressor/serf_xor_compressor.h"
#include "compressor_32/serf_xor_compressor_32.h"
#include "decompressor/serf_xor_decompressor.h"
#include "decompressor_32/serf_xor_decompressor_32.h"
#include <stdexcept>
#include <string>
#include <climits>
#ifdef TSCB_INSTRUMENT
#include "counters.h"
static thread_local struct {
    uint64_t total_values, block_count, xor_zero_count;
} last_instrument;
BB_INSTRUMENT_GETTER("{" BB_INSTRUMENT_FIELD(total_values) "," BB_INSTRUMENT_FIELD(block_count) "," BB_INSTRUMENT_FIELD(xor_zero_count) "}",
    last_instrument.total_values, last_instrument.block_count, last_instrument.xor_zero_count)
#endif
static_assert(sizeof(long)==8, "Serf XOR fixed requires LP64");
namespace serf_xor {
struct Codec::Impl {
  Config c;
  std::unique_ptr<SerfXORCompressor> x64;
  std::unique_ptr<SerfXORCompressor32> x32;
  size_t expected=0,added=0;
  SerfXORDecompressor d64;
  SerfXORDecompressor32 d32;
  explicit Impl(Config config): c(config),d64(config.adjustment) {
    if((c.width!=32 && c.width!=64) || !std::isfinite(c.epsilon) || c.epsilon<=0 || c.window==0 || c.window>65535 ||
       (c.width==32 && (!std::isfinite(float(c.epsilon)) || float(c.epsilon)<=0)) ||
       (c.width==32 && c.adjustment!=0))
      throw std::invalid_argument("invalid Serf configuration");
    {
      if(c.width==64) x64=std::make_unique<SerfXORCompressor>(c.window,c.epsilon,c.adjustment);
      else x32=std::make_unique<SerfXORCompressor32>(c.window,float(c.epsilon));
    }
  }
  template<class T> void check(const T* v,size_t n,unsigned width) {
    if(c.width!=width || !v || n==0 || n>65535) throw std::invalid_argument("wrong type, null input or count outside 1..65535");
    for(size_t i=0;i<n;++i) if(!std::isfinite(v[i]) || !std::isfinite(v[i]+T(c.adjustment)) || !std::isfinite((v[i]+T(c.adjustment))+T(c.epsilon)) || !std::isfinite((v[i]+T(c.adjustment))-T(c.epsilon))) throw std::invalid_argument("nonfinite input/adjustment overflow");
  }
  void check_input(const uint8_t* p,size_t n,size_t limit,unsigned width) {
    if(width!=c.width || !p || !n || n>INT_MAX || !limit || limit>65535) throw std::invalid_argument("invalid decode argument");
  }
};
static Encoded result(const Array<uint8_t>& b,uint64_t bits) {return {{b.begin(),b.end()},bits};}
Codec::Codec(Config c):impl_(std::make_unique<Impl>(c)) {}
Codec::~Codec()=default;
Codec::Codec(Codec&&) noexcept=default;
Codec& Codec::operator=(Codec&&) noexcept=default;
Config Codec::configuration()const{auto c=impl_->c;if(c.width==32)c.epsilon=float(c.epsilon);return c;}
size_t Codec::pending_values()const{return impl_->added;}
void Codec::reset(){auto fresh=std::make_unique<Impl>(impl_->c);impl_=std::move(fresh);}
void Codec::begin_block(size_t n){auto&p=*impl_;if(p.expected||!n||n>65535)throw std::invalid_argument("active block or invalid count");p.expected=n;p.added=0;}
void Codec::append(const double*v,size_t n){auto&p=*impl_;if(!p.expected||n>p.expected-p.added)throw std::invalid_argument("block count mismatch");p.check(v,n,64);for(size_t i=0;i<n;i++){p.x64->AddValue(v[i]);++p.added;}}
void Codec::append(const float*v,size_t n){auto&p=*impl_;if(!p.expected||n>p.expected-p.added)throw std::invalid_argument("block count mismatch");p.check(v,n,32);for(size_t i=0;i<n;i++){p.x32->AddValue(v[i]);++p.added;}}
void Codec::add(double v){append(&v,1);}void Codec::add(float v){append(&v,1);}
Encoded Codec::finish_block(){auto&p=*impl_;if(!p.expected||p.expected!=p.added)throw std::invalid_argument("unfinished block count");Encoded out;
 if(p.x64){p.x64->Close();out=result(p.x64->compressed_bytes_last_block(),p.x64->compressed_size_last_block());}
 else{p.x32->Close();out=result(p.x32->compressed_bytes_last_block(),p.x32->compressed_size_last_block());}
#ifdef TSCB_INSTRUMENT
 last_instrument = {p.added, 1, p.x64 ? p.x64->TakeInstrumentXorZeroCount()
                                       : p.x32->TakeInstrumentXorZeroCount()};
#endif
 p.expected=p.added=0;return out;}
Encoded Codec::encode(const double*v,size_t n){begin_block(n);append(v,n);return finish_block();}
Encoded Codec::encode(const float*v,size_t n){begin_block(n);append(v,n);return finish_block();}
std::vector<double> Codec::decode_f64(const uint8_t* p,size_t n,size_t limit) {
  impl_->check_input(p,n,limit,64);
  if(impl_->x64) return impl_->d64.Decompress(p,n,limit);
  throw std::logic_error("wrong XOR width");
}
std::vector<float> Codec::decode_f32(const uint8_t* p,size_t n,size_t limit) {
  impl_->check_input(p,n,limit,32);
  if(impl_->x32) return impl_->d32.Decompress(p,n,limit);
  throw std::logic_error("wrong XOR width");
}
}
struct serf_xor_context {
  serf_xor::Config config;
  serf_xor::Codec codec;
  serf_xor::Encoded encoded;
  std::vector<float> f;
  std::vector<double> d;
  explicit serf_xor_context(serf_xor::Config c):config(c),codec(c) {}
};
static thread_local std::string last_error;
template<class F> static int guarded(F&& f) noexcept {
  try {f();last_error.clear();return 0;} catch(const std::exception& e) {last_error=e.what();return -1;} catch(...) {last_error="unknown Serf error";return -1;}
}
extern "C" {
const char* serf_xor_last_error() {return last_error.c_str();}
int serf_xor_create(const serf_xor_config* c,serf_xor_context** out) {
  if(out) *out=nullptr;
  return guarded([&]{if(!c || !out) throw std::invalid_argument("null config/result");
    *out=new serf_xor_context({c->width,c->epsilon,c->window,c->adjustment});});
}
void serf_xor_destroy(serf_xor_context* p) {delete p;}
int serf_xor_encode(serf_xor_context* p,const void* v,size_t count,const uint8_t** out,size_t* bytes,uint64_t* bits) {
  if(out)*out=nullptr;if(bytes)*bytes=0;if(bits)*bits=0;
  return guarded([&]{if(!p || !out || !bytes || !bits) throw std::invalid_argument("null encode argument");
    p->encoded=p->config.width==32?p->codec.encode(static_cast<const float*>(v),count):p->codec.encode(static_cast<const double*>(v),count);
    *out=p->encoded.bytes.data();*bytes=p->encoded.bytes.size();*bits=p->encoded.bits;});
}
int serf_xor_decode(serf_xor_context* p,const uint8_t* in,size_t bytes,size_t limit,const void** out,size_t* count) {
  if(out)*out=nullptr;if(count)*count=0;
  return guarded([&]{if(!p || !out || !count) throw std::invalid_argument("null decode argument");
    if(p->config.width==32) {p->f=p->codec.decode_f32(in,bytes,limit);*out=p->f.data();*count=p->f.size();}
    else {p->d=p->codec.decode_f64(in,bytes,limit);*out=p->d.data();*count=p->d.size();}});
}
}

extern "C" {
int serf_xor_begin(serf_xor_context*p,size_t count){return guarded([&]{if(!p)throw std::invalid_argument("null context");p->codec.begin_block(count);});}
int serf_xor_append(serf_xor_context*p,const void*v,size_t count){return guarded([&]{if(!p)throw std::invalid_argument("null context");if(p->config.width==32)p->codec.append(static_cast<const float*>(v),count);else p->codec.append(static_cast<const double*>(v),count);});}
int serf_xor_add(serf_xor_context*p,const void*v){return serf_xor_append(p,v,1);}
int serf_xor_finish(serf_xor_context*p,const uint8_t**out,size_t*bytes,uint64_t*bits){
 if(out)*out=nullptr;if(bytes)*bytes=0;if(bits)*bits=0;
 return guarded([&]{if(!p||!out||!bytes||!bits)throw std::invalid_argument("null finish argument");p->encoded=p->codec.finish_block();*out=p->encoded.bytes.data();*bytes=p->encoded.bytes.size();*bits=p->encoded.bits;});
}
int serf_xor_reset(serf_xor_context*p){return guarded([&]{if(!p)throw std::invalid_argument("null context");p->codec.reset();p->encoded={};p->f.clear();p->d.clear();});}
int serf_xor_get_config(const serf_xor_context*p,serf_xor_config*out){return guarded([&]{if(!p||!out)throw std::invalid_argument("null config argument");auto c=p->codec.configuration();*out={c.width,c.epsilon,c.window,c.adjustment};});}
int serf_xor_pending(const serf_xor_context*p,size_t*out){return guarded([&]{if(!p||!out)throw std::invalid_argument("null pending argument");*out=p->codec.pending_values();});}
}
