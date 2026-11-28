/* GPL-3.0-or-later. New common adapter: upstream has no wire codec. */
#include "plr.h"
#include <float.h>
#include <math.h>
#include <string.h>
_Static_assert(sizeof(double)==8 && DBL_MANT_DIG==53,"binary64 required");
static uint64_t get64(const uint8_t *p) {
    uint64_t u=0; for(unsigned i=0;i<8;i++) u|=(uint64_t)p[i]<<(8*i); return u;
}
static void put64(uint8_t *p,uint64_t u) { for(unsigned i=0;i<8;i++) p[i]=(uint8_t)(u>>(8*i)); }
static double getf(const uint8_t *p) { uint64_t u=get64(p); double v; memcpy(&v,&u,8); return v; }
static void putf(uint8_t *p,double v) { uint64_t u; memcpy(&u,&v,8); put64(p,u); }
int plr_pack(size_t n,const plr_segment *s,size_t k,uint8_t *dst,size_t cap,size_t *written) {
    if(!written) return PLR_INVALID;
    *written=0;
    if(n>PLR_MAX_VALUES || k>n || (n==0)!=(k==0) || (k&&!s)||!dst) return PLR_INVALID;
    size_t bytes=8+24*k; if(cap<bytes) return PLR_CAPACITY;
    for(size_t j=0;j<k;j++) {
        double x=s[j].start;
        if(!isfinite(x)||x<0||x>=(double)n||floor(x)!=x||
           (j==0?x!=0:x<=s[j-1].start)||!isfinite(s[j].slope)||!isfinite(s[j].intercept)||
           s[j].stop!=(j+1<k?s[j+1].start:DBL_MAX)) return PLR_INVALID;
    }
    put64(dst,(uint64_t)n);
    for(size_t j=0;j<k;j++) {
        uint8_t *p=dst+8+24*j; put64(p,(uint64_t)s[j].start);
        putf(p+8,s[j].slope); putf(p+16,s[j].intercept);
    }
    *written=bytes; return PLR_OK;
}
int plr_decode(const uint8_t *src,size_t bytes,double *dst,size_t cap,size_t max_values,size_t *count) {
    if(!count) return PLR_INVALID;
    *count=0;
    if(!src||bytes<8||(bytes-8)%24) return PLR_INVALID;
    uint64_t nn=get64(src); size_t k=(bytes-8)/24;
    if(nn>PLR_MAX_VALUES||nn>max_values||nn>cap) return PLR_CAPACITY;
    size_t n=(size_t)nn;
    if(k>n||(n==0)!=(k==0)||(n&&!dst)) return PLR_INVALID;
    uint64_t last=0;
    for(size_t j=0;j<k;j++) {
        const uint8_t *p=src+8+24*j; uint64_t start=get64(p);
        if(start>=nn||(j==0?start!=0:start<=last)||
           !isfinite(getf(p+8))||!isfinite(getf(p+16))) return PLR_INVALID;
        last=start;
    }
    for(size_t j=0;j<k;j++) {
        const uint8_t *p=src+8+24*j;
        size_t start=(size_t)get64(p),stop=j+1<k?(size_t)get64(p+24):n;
        double a=getf(p+8),b=getf(p+16);
        for(size_t i=start;i<stop;i++) {
            double y=a*(double)i+b;
            if(!isfinite(y)) return PLR_NUMERIC;
            dst[i]=y;
        }
    }
    *count=n; return PLR_OK;
}

/* PLRXY2 adapter: the real axis is always transmitted, never inferred from n. */
static int axis_valid(const double*x,size_t n){
 if(n&&!x)return 0;
 for(size_t i=0;i<n;i++)if(!isfinite(x[i])||x[i]>=DBL_MAX||(i&&x[i]<=x[i-1]))return 0;
 return 1;
}
static int check_models(const double*x,size_t n,const plr_segment*s,size_t k){
 if(n>PLR_MAX_VALUES||k>n||(n==0)!=(k==0)||(k&&!s)||!axis_valid(x,n))return PLR_INVALID;
 size_t i=0;
 for(size_t j=0;j<k;j++){
  if(i>=n||s[j].start!=x[i]||!isfinite(s[j].slope)||!isfinite(s[j].intercept)||
   s[j].stop!=(j+1<k?s[j+1].start:DBL_MAX)||s[j].stop<=s[j].start)return PLR_INVALID;
  do{i++;}while(i<n&&x[i]<s[j].stop);
 }
 return i==n?PLR_OK:PLR_INVALID;
}
int plr_pack_xy(const double*x,size_t n,const plr_segment*s,size_t k,uint8_t*dst,size_t cap,size_t*written){
 if(!written)return PLR_INVALID;*written=0;
 int e=check_models(x,n,s,k);if(e||!dst)return PLR_INVALID;
 size_t bytes=24+32*k+8*n;if(cap<bytes)return PLR_CAPACITY;
 memcpy(dst,"PLRXY2\0\0",8);put64(dst+8,n);put64(dst+16,k);
 for(size_t j=0;j<k;j++){uint8_t*p=dst+24+32*j;putf(p,s[j].start);putf(p+8,s[j].stop);putf(p+16,s[j].slope);putf(p+24,s[j].intercept);}
 for(size_t i=0;i<n;i++)putf(dst+24+32*k+8*i,x[i]);
 *written=bytes;return PLR_OK;
}
int plr_decode_xy(const uint8_t*src,size_t bytes,double*y,double*x,size_t cap,size_t limit,size_t*count){
 if(!count)return PLR_INVALID;*count=0;
 if(!src||bytes<24||memcmp(src,"PLRXY2\0\0",8))return PLR_INVALID;
 uint64_t nn=get64(src+8),kk=get64(src+16);
 if(nn>PLR_MAX_VALUES||nn>limit||nn>cap)return PLR_CAPACITY;
 if(kk>nn||(nn==0)!=(kk==0)||(nn&&!y))return PLR_INVALID;
 size_t n=(size_t)nn,k=(size_t)kk;if(bytes!=24+32*k+8*n)return PLR_INVALID;
 const uint8_t*axis=src+24+32*k;double prev=0;
 for(size_t i=0;i<n;i++){double a=getf(axis+8*i);if(!isfinite(a)||a>=DBL_MAX||(i&&a<=prev))return PLR_INVALID;prev=a;}
 size_t i=0;
 for(size_t j=0;j<k;j++){
  const uint8_t*p=src+24+32*j;double start=getf(p),stop=getf(p+8);
  if(i>=n||start!=getf(axis+8*i)||stop!=(j+1<k?getf(p+32):DBL_MAX)||stop<=start||
   !isfinite(getf(p+16))||!isfinite(getf(p+24)))return PLR_INVALID;
  do{i++;}while(i<n&&getf(axis+8*i)<stop);
 }
 if(i!=n)return PLR_INVALID;
 i=0;
 for(size_t j=0;j<k;j++){
  const uint8_t*p=src+24+32*j;double stop=getf(p+8),a=getf(p+16),b=getf(p+24);
  do{double axis_value=getf(axis+8*i),value=a*axis_value+b;if(!isfinite(value))return PLR_NUMERIC;
   y[i]=value;if(x)x[i]=axis_value;i++;
  }while(i<n&&getf(axis+8*i)<stop);
 }
 *count=n;return PLR_OK;
}

/* Legacy model payload (n followed by k records), with a distinct frame. */
