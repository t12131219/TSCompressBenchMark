#include "serf_qt.hpp"
#include "serf_qt.h"
#include "compressor/serf_qt_compressor.h"
#include "compressor_32/serf_qt_compressor_32.h"
#include "decompressor/serf_qt_decompressor.h"
#include "decompressor_32/serf_qt_decompressor_32.h"
#include <climits>
#include <stdexcept>
#include <string>
static_assert(sizeof(long)==8, "Serf Qt fixed requires LP64 (64-bit long)");
namespace serf_qt {
Codec::Codec(Config c):config_(c) {
  if ((c.width!=32 && c.width!=64) || !std::isfinite(c.epsilon) || c.epsilon<=0)
    throw std::invalid_argument("invalid Qt configuration");
  double effective=c.width==32?double(float(c.epsilon)*0.99f):c.epsilon*0.999;
  if(!std::isfinite(effective) || effective<=0 || !std::isfinite(2*effective) || (c.width==32 && !std::isfinite(2*float(effective))))
    throw std::invalid_argument("invalid effective Qt epsilon");
}
template<class T> static void check(const T* p,size_t n,unsigned width) {
  if(width!=sizeof(T)*8 || !p || !n || n>65535) throw std::invalid_argument("wrong type, null input or count outside 1..65535");
  for(size_t i=0;i<n;++i) if(!std::isfinite(p[i])) throw std::invalid_argument("nonfinite input");
}
static Encoded result(const Array<uint8_t>& b,uint64_t bits) {return {{b.begin(),b.end()},bits};}
Encoded Codec::encode(const double* v,size_t n) const {
  check(v,n,config_.width);SerfQtCompressor q(n,config_.epsilon);
  for(size_t i=0;i<n;++i) q.AddValue(v[i]);q.Close();
  return result(q.compressed_bytes(),q.get_compressed_size_in_bits());
}
Encoded Codec::encode(const float* v,size_t n) const {
  check(v,n,config_.width);SerfQtCompressor32 q(n,float(config_.epsilon));
  for(size_t i=0;i<n;++i) q.AddValue(v[i]);q.Close();
  return result(q.compressed_bytes(),q.stored_compressed_size_in_bits());
}
static void check_input(const uint8_t* p,size_t n,size_t limit,unsigned width,unsigned expected) {
  if(width!=expected || !p || n<(width==64?10U:6U) || n>INT_MAX || !limit || limit>65535) throw std::invalid_argument("invalid/truncated Qt input");
  size_t count=(size_t(p[0])<<8)|p[1];if(!count || count>limit) throw std::runtime_error("Qt output count exceeds limit");
}
std::vector<double> Codec::decode_f64(const uint8_t* p,size_t n,size_t limit) const {
  check_input(p,n,limit,64,config_.width);SerfQtDecompressor d;return d.Decompress(p,n);
}
std::vector<float> Codec::decode_f32(const uint8_t* p,size_t n,size_t limit) const {
  check_input(p,n,limit,32,config_.width);SerfQtDecompressor32 d;return d.Decompress(p,n);
}
struct Encoder::Impl {
 Config c;size_t expected=0,added=0,block_size=0;
 std::unique_ptr<SerfQtCompressor>q64;std::unique_ptr<SerfQtCompressor32>q32;
 explicit Impl(Config cfg):c(cfg){Codec validation(cfg);}
};
Encoder::Encoder(Config c):impl_(std::make_unique<Impl>(c)){}
Encoder::~Encoder()=default;Encoder::Encoder(Encoder&&)noexcept=default;Encoder&Encoder::operator=(Encoder&&)noexcept=default;
Config Encoder::configuration()const{auto c=impl_->c;c.epsilon=c.width==32?double(float(c.epsilon)*.99f):c.epsilon*.999;return c;}
size_t Encoder::pending_values()const{return impl_->added;}
void Encoder::reset(){*impl_=Impl(impl_->c);}
void Encoder::begin_block(size_t n){auto&p=*impl_;if(p.expected||!n||n>65535)throw std::invalid_argument("active block or invalid count");
 if(n!=p.block_size){
  if(p.c.width==64)p.q64=std::make_unique<SerfQtCompressor>(n,p.c.epsilon);
  else p.q32=std::make_unique<SerfQtCompressor32>(n,float(p.c.epsilon));
  p.block_size=n;
 }
 p.expected=n;p.added=0;}
void Encoder::append(const double*v,size_t n){auto&p=*impl_;if(!p.expected||n>p.expected-p.added)throw std::invalid_argument("block count mismatch");check(v,n,p.c.width);for(size_t i=0;i<n;i++){p.q64->AddValue(v[i]);++p.added;}}
void Encoder::append(const float*v,size_t n){auto&p=*impl_;if(!p.expected||n>p.expected-p.added)throw std::invalid_argument("block count mismatch");check(v,n,p.c.width);for(size_t i=0;i<n;i++){p.q32->AddValue(v[i]);++p.added;}}
void Encoder::add(double v){append(&v,1);}void Encoder::add(float v){append(&v,1);}
Encoded Encoder::finish_block(){auto&p=*impl_;if(!p.expected||p.expected!=p.added)throw std::invalid_argument("unfinished block count");Encoded out;
 if(p.q64){p.q64->Close();out=result(p.q64->compressed_bytes(),p.q64->get_compressed_size_in_bits());}else{p.q32->Close();out=result(p.q32->compressed_bytes(),p.q32->stored_compressed_size_in_bits());}
 p.expected=p.added=0;return out;}

}
struct serf_qt_context {
  serf_qt::Config config;serf_qt::Codec codec;serf_qt::Encoder online,batch;serf_qt::Encoded encoded;
  std::vector<float> f;std::vector<double> d;
  explicit serf_qt_context(serf_qt::Config c):config(c),codec(c),online(c),batch(c) {}
};
static thread_local std::string last_error;
template<class F> static int guarded(F f) noexcept {try{f();last_error.clear();return 0;}catch(const std::exception& e){last_error=e.what();return -1;}catch(...){last_error="unknown Qt error";return -1;}}
extern "C" {
const char* serf_qt_last_error(void) {return last_error.c_str();}
int serf_qt_create(const serf_qt_config* c,serf_qt_context** out) {
  if(out)*out=nullptr;return guarded([&]{if(!c || !out)throw std::invalid_argument("null config/output");*out=new serf_qt_context({c->width,c->epsilon});});
}
void serf_qt_destroy(serf_qt_context* c) {delete c;}
int serf_qt_encode(serf_qt_context* c,const void* p,size_t n,const uint8_t** out,size_t* bytes,uint64_t* bits) {
  if(out)*out=nullptr;if(bytes)*bytes=0;if(bits)*bits=0;
  return guarded([&]{if(!c || !out || !bytes || !bits)throw std::invalid_argument("null encode argument");
    c->batch.begin_block(n);
    try {
      if(c->config.width==32)c->batch.append(static_cast<const float*>(p),n);
      else c->batch.append(static_cast<const double*>(p),n);
      c->encoded=c->batch.finish_block();
    } catch (...) {
      c->batch.reset();
      throw;
    }
    *out=c->encoded.bytes.data();*bytes=c->encoded.bytes.size();*bits=c->encoded.bits;});
}
int serf_qt_decode(serf_qt_context* c,const uint8_t* p,size_t n,size_t limit,const void** out,size_t* count) {
  if(out)*out=nullptr;if(count)*count=0;
  return guarded([&]{if(!c || !out || !count)throw std::invalid_argument("null decode argument");
    if(c->config.width==32){c->f=c->codec.decode_f32(p,n,limit);*out=c->f.data();*count=c->f.size();}
    else{c->d=c->codec.decode_f64(p,n,limit);*out=c->d.data();*count=c->d.size();}});
}
}

extern "C" {
int serf_qt_begin(serf_qt_context*p,size_t n){return guarded([&]{if(!p)throw std::invalid_argument("null context");p->online.begin_block(n);});}
int serf_qt_append(serf_qt_context*p,const void*v,size_t n){return guarded([&]{if(!p)throw std::invalid_argument("null context");if(p->config.width==32)p->online.append(static_cast<const float*>(v),n);else p->online.append(static_cast<const double*>(v),n);});}
int serf_qt_add(serf_qt_context*p,const void*v){return serf_qt_append(p,v,1);}
int serf_qt_finish(serf_qt_context*p,const uint8_t**out,size_t*bytes,uint64_t*bits){if(out)*out=nullptr;if(bytes)*bytes=0;if(bits)*bits=0;
 return guarded([&]{if(!p||!out||!bytes||!bits)throw std::invalid_argument("null finish argument");p->encoded=p->online.finish_block();*out=p->encoded.bytes.data();*bytes=p->encoded.bytes.size();*bits=p->encoded.bits;});}
int serf_qt_reset(serf_qt_context*p){return guarded([&]{if(!p)throw std::invalid_argument("null context");p->online.reset();p->batch.reset();p->encoded={};p->f.clear();p->d.clear();});}
int serf_qt_get_config(const serf_qt_context*p,serf_qt_config*out){return guarded([&]{if(!p||!out)throw std::invalid_argument("null config argument");auto c=p->online.configuration();*out={c.width,c.epsilon};});}
int serf_qt_pending(const serf_qt_context*p,size_t*out){return guarded([&]{if(!p||!out)throw std::invalid_argument("null pending argument");*out=p->online.pending_values();});}
}
