#include "neats/neats.h"
#include "neats/neats.hpp"
#include <cstdlib>
#include <cstring>
#include <exception>
#include <new>
#include <stdexcept>
#include <string>
namespace {
thread_local std::string error;
template<class F> int guarded(F function) {
    error.clear();
    try { function(); return NTS_OK; }
    catch(const std::bad_alloc&) { error="allocation failed"; return NTS_NOMEM; }
    catch(const std::invalid_argument& e) { error=e.what(); return NTS_INVALID; }
    catch(const std::exception& e) { error=e.what(); return NTS_INTERNAL; }
    catch(...) { error="unknown C++ exception"; return NTS_INTERNAL; }
}
template<class T> T *copy(const std::vector<T>& values) {
    if(values.empty()) return nullptr;
    auto p=static_cast<T*>(std::malloc(values.size()*sizeof(T)));
    if(!p) throw std::bad_alloc();
    std::memcpy(p,values.data(),values.size()*sizeof(T)); return p;
}
}
extern "C" void nts_free(void *p) {std::free(p);}
extern "C" const char *nts_last_error(void) {return error.c_str();}

struct nts_loaded {neats::Loaded value;explicit nts_loaded(std::span<const uint8_t> bytes,size_t max):value(bytes,max){}};
namespace {
neats::Configuration config(const nts_configuration* c){
 if(!c||(c->algorithm!=1&&c->algorithm!=2)||c->max_bpc<0||c->max_bpc>32||(c->coefficient_bits!=32&&c->coefficient_bits!=64)||(c->model_cost_only!=0&&c->model_cost_only!=1))throw std::invalid_argument("configuration");
 return {neats::Algorithm(c->algorithm),uint8_t(c->max_bpc),uint8_t(c->coefficient_bits),bool(c->model_cost_only)};
}
neats::DecodeBackend backend(int b){if(b<0||b>1)throw std::invalid_argument("decode backend");return neats::DecodeBackend(b);}
template<class T,class F> int array_call(T** out,size_t* n,F f){
 if(out)*out=nullptr;if(n)*n=0;
 return guarded([&]{if(!out||!n)throw std::invalid_argument("output pointers");auto result=f();*out=copy(result);*n=result.size();});
}
void handle(const nts_loaded* h){if(!h)throw std::invalid_argument("null loaded handle");}
}
extern "C" int nts_compress_integers(const int64_t* v,size_t n,const nts_configuration* c,uint8_t** out,size_t* bytes){return array_call(out,bytes,[&]{if(!v&&n)throw std::invalid_argument("input pointer");return neats::compress_integers({v,n},config(c));});}
extern "C" int nts_load(const uint8_t* b,size_t n,size_t max,nts_loaded** out){if(out)*out=nullptr;return guarded([&]{if(!out||(!b&&n))throw std::invalid_argument("load pointer");*out=new nts_loaded({b,n},max);});}
extern "C" void nts_loaded_destroy(nts_loaded* h){delete h;}
extern "C" int nts_loaded_info(const nts_loaded* h,size_t* size,nts_configuration* c,nts_execution* e){return guarded([&]{handle(h);if(!size||!c||!e)throw std::invalid_argument("info pointer");*size=h->value.size();auto cfg=h->value.configuration();*c={int(cfg.algorithm),cfg.max_bpc,cfg.coefficient_bits,int(cfg.model_cost_only)};auto ex=h->value.last_execution();*e={int(ex.backend),ex.lanes,ex.native_calls};});}
extern "C" int nts_loaded_decode_integers(nts_loaded* h,int b,int64_t** out,size_t* n){return array_call(out,n,[&]{handle(h);return h->value.decode_integers(backend(b));});}
extern "C" int nts_loaded_access_integers(nts_loaded* h,const uint32_t* i,size_t count,int64_t** out,size_t* n){return array_call(out,n,[&]{handle(h);if(!i&&count)throw std::invalid_argument("indices pointer");return h->value.access_integers({i,count});});}
extern "C" int nts_loaded_range_integers(nts_loaded* h,uint32_t a,uint32_t end,int b,int64_t** out,size_t* n){return array_call(out,n,[&]{handle(h);return h->value.range_integers(a,end,backend(b));});}

extern "C" int nts_loaded_models(const nts_loaded* h,uint64_t* counts){return guarded([&]{handle(h);if(!counts)throw std::invalid_argument("model counts pointer");auto v=h->value.model_counts();std::copy(v.begin(),v.end(),counts);});}
