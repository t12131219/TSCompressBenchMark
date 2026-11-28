#include "alp_native.h"
#include <cstdlib>
extern "C" {
int bb_alp_encode(const void *src,size_t count,unsigned width,int mode,void **out,size_t *bytes){
 if(!src||!out||!bytes||(width!=32&&width!=64)||!count)return 1;size_t cap=alpn_compress_bound(count,width);if(!cap)return 1;void*p=std::malloc(cap);if(!p)return 2;size_t n=0;alpn_stats st{};auto r=alpn_compress(src,count,width,(alpn_mode)mode,p,cap,&n,&st);if(r){std::free(p);return r;}*out=p;*bytes=n;return 0;}
int bb_alp_decode(const void *src,size_t bytes,size_t max_count,void **out,size_t *count,unsigned *width){if(!src||!out||!count||!width)return 1;unsigned w;size_t n;if(alpn_inspect(src,bytes,&w,&n)||n>max_count)return 3;size_t cap=n*(w/8);void*p=std::malloc(cap);if(!p)return 2;size_t got=0;auto r=alpn_decompress(src,bytes,max_count,p,n,&got);if(r){std::free(p);return r;}*out=p;*count=got;*width=w;return 0;}
void bb_alp_free(void*p){std::free(p);}
}
