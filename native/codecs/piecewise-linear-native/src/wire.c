/* Common model storage / reconstruction adaptation, not upstream codec. */
#include "internal.h"
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <float.h>
#include <limits.h>
_Static_assert(CHAR_BIT==8 && sizeof(double)==8 && DBL_MANT_DIG==53,"binary64 required");
static void put(uint8_t*p,uint64_t v,int n){for(int j=0;j<n;j++)p[j]=(uint8_t)(v>>(8*j));}
static uint64_t get(const uint8_t*p,int n){uint64_t v=0;for(int j=0;j<n;j++)v|=(uint64_t)p[j]<<(8*j);return v;}
static int effective(uint32_t d,uint32_t len){return len?(int)(d<len?d:len-1):-1;}
void pl_free(void*p){free(p);}
int pl_check(const double*y,size_t n,const pl_config*c){
 if(!c||n>256||(!y&&n)||c->mode<0||c->mode>5||c->degree_min<0||c->degree_min>=c->degree_max||c->degree_max>3||c->budget<1||c->budget>32||c->budget<c->degree_min+1||((c->mode==3||c->mode==4)&&c->budget<2))return PL_ARGUMENT;
 for(size_t i=0;i<n;i++)if(!isfinite(y[i])||fabs(y[i])>1e100)return PL_ARGUMENT;
 return PL_OK;
}
size_t pl_work_estimate(size_t n,const pl_config*c){
 if(!c||n>65535||c->budget<1||c->budget>65535)return SIZE_MAX;
 size_t w=n+1,b=(size_t)c->budget+1;
 if(w>SIZE_MAX/w/24||b>SIZE_MAX/w/64)return SIZE_MAX;
 size_t cache=3*w*w*8,prefix=21*w*8,dp=64*b*w,other=256*(n+b+2);
 if(cache>SIZE_MAX-prefix||cache+prefix>SIZE_MAX-dp||cache+prefix+dp>SIZE_MAX-other)return SIZE_MAX;
 return cache+prefix+dp+other;
}
int pl_check_ex(const double*x,const double*y,size_t n,const pl_config*c,size_t limit){
 if(!c||n>65535||(!y&&n)||c->mode<0||c->mode>5||c->degree_min<0||c->degree_min>=c->degree_max||c->degree_max>3||c->budget<1||c->budget>65535||c->budget<c->degree_min+1||((c->mode==3||c->mode==4)&&c->budget<2))return PL_ARGUMENT;
 for(size_t i=0;i<n;i++)if(!isfinite(y[i])||(x&&!isfinite(x[i])))return PL_ARGUMENT;
 size_t estimate=pl_work_estimate(n,c);if(n&&(estimate==SIZE_MAX||estimate>limit))return PL_ALLOC;
 return PL_OK;
}
int pl_store_ex(const pl_model*m,size_t s,size_t n,const double*x,pl_blob*b){
 if(!b)return PL_ARGUMENT;
 b->data=NULL;b->bytes=0;
 if(n>65535||s>65535||(!m&&s)||(n&&!s))return PL_ARGUMENT;
 size_t bytes=6;uint32_t last=0;
 for(size_t i=0;i<s;i++){
  if(m[i].start!=last||m[i].end<last||m[i].end>n||m[i].degree>2)return PL_NUMERIC;
  int d=effective(m[i].degree,m[i].end-last);
  for(int j=0;j<=d;j++)if(!isfinite(m[i].coefficient[j]))return PL_NUMERIC;
  bytes+=3+8*(size_t)(d+1);last=m[i].end;
 }
 if(last!=n)return PL_NUMERIC;
 size_t total=x?9+bytes+8*n:bytes;
 uint8_t*frame=(uint8_t*)malloc(total);if(!frame)return PL_ALLOC;
 uint8_t*p=frame;
 if(x){memcpy(frame,"PLX2",4);frame[4]=1;put(frame+5,bytes,4);p+=9;}
 put(p,n,4);put(p+4,s,2);size_t at=6;last=0;
 for(size_t i=0;i<s;i++){
  put(p+at,m[i].end,2);p[at+2]=(uint8_t)m[i].degree;at+=3;
  int d=effective(m[i].degree,m[i].end-last);
  for(int j=0;j<=d;j++){uint64_t bits;memcpy(&bits,&m[i].coefficient[j],8);put(p+at,bits,8);at+=8;}
  last=m[i].end;
 }
 if(x)for(size_t i=0;i<n;i++){uint64_t bits;memcpy(&bits,x+i,8);put(p+bytes+8*i,bits,8);}
 b->data=frame;b->bytes=total;return PL_OK;
}
int pl_store(const pl_model*m,size_t s,size_t n,pl_blob*b){return pl_store_ex(m,s,n,NULL,b);}
typedef struct{const uint8_t*model,*axis;size_t bytes,n,s;} frame;
static int parse_frame(const uint8_t*p,size_t bytes,size_t max_values,frame*f,pl_model*m,size_t model_cap){
 if(!p||bytes<6)return PL_FORMAT;
 f->axis=NULL;f->model=p;f->bytes=bytes;
 if(bytes>=4&&!memcmp(p,"PLX2",4)){
  if(bytes<15||p[4]!=1)return PL_FORMAT;
  size_t length=(size_t)get(p+5,4);if(length<6||length>bytes-9)return PL_FORMAT;
  f->model=p+9;f->bytes=length;f->axis=p+9+length;
 }
 p=f->model;bytes=f->bytes;f->n=(size_t)get(p,4);f->s=(size_t)get(p+4,2);
 if(f->n>65535||f->n>max_values)return PL_ARGUMENT;
 if(f->s>65535||(f->n&&!f->s)||(!f->n&&f->s))return PL_FORMAT;
 size_t at=6;uint32_t last=0;
 for(size_t i=0;i<f->s;i++){
  if(bytes-at<3)return PL_FORMAT;
  uint32_t end=(uint32_t)get(p+at,2),d=p[at+2];at+=3;
  if(end<last||end>f->n||d>2)return PL_FORMAT;
  int eff=effective(d,end-last);if(bytes-at<8*(size_t)(eff+1))return PL_FORMAT;
  pl_model current={last,end,d,{0,0,0}};
  for(int j=0;j<=eff;j++){uint64_t bits=get(p+at,8);at+=8;memcpy(&current.coefficient[j],&bits,8);if(!isfinite(current.coefficient[j]))return PL_FORMAT;}
  if(m){if(i>=model_cap)return PL_ARGUMENT;m[i]=current;}last=end;
 }
 if(last!=f->n||at!=bytes)return PL_FORMAT;
 return PL_OK;
}
static int complete_frame(const uint8_t*p,size_t bytes,size_t max_values,frame*f,pl_model*m,size_t model_cap){
 int e=parse_frame(p,bytes,max_values,f,m,model_cap);if(e)return e;
 if(f->axis){
  size_t offset=(size_t)(f->axis-p);if(bytes-offset!=8*f->n)return PL_FORMAT;
  for(size_t i=0;i<f->n;i++){uint64_t bits=get(f->axis+8*i,8);double x;memcpy(&x,&bits,8);if(!isfinite(x))return PL_FORMAT;}
 }
 return PL_OK;
}
static int decode_impl(const uint8_t*p,size_t bytes,double*out,size_t cap,size_t max_values,size_t*count,int extended){
 if(!count)return PL_ARGUMENT;*count=0;
 if(!extended&&bytes>=4&&p&&!memcmp(p,"PLX2",4))return PL_FORMAT;
 frame f;int e=complete_frame(p,bytes,extended?max_values:(max_values<256?max_values:256),&f,NULL,0);if(e)return e;
 if(!extended&&f.s>256)return PL_FORMAT;
 if(f.n>cap||(!out&&f.n))return PL_ARGUMENT;
 pl_model small[256],*m=f.s<=256?small:(pl_model*)malloc(f.s*sizeof(pl_model));if(!m)return PL_ALLOC;
 e=complete_frame(p,bytes,max_values,&f,m,f.s);if(e)goto end;
 for(size_t i=0;i<f.s;i++)for(uint32_t j=m[i].start;j<m[i].end;j++){
  double x=(double)(j+1)/(double)f.n;
  if(f.axis){uint64_t bits=get(f.axis+8*j,8);memcpy(&x,&bits,8);}
  double y=0;int eff=effective(m[i].degree,m[i].end-m[i].start);
  for(int k=0;k<=eff;k++)y+=m[i].coefficient[k]*pow(x,k);
  if(!isfinite(y)){e=PL_NUMERIC;goto end;}out[j]=y;
 }
 *count=f.n;
end:if(m!=small)free(m);return e;
}
int pl_decode(const uint8_t*p,size_t b,double*y,size_t c,size_t limit,size_t*n){return decode_impl(p,b,y,c,limit,n,0);}
int pl_decode_ex(const uint8_t*p,size_t b,double*y,size_t c,size_t limit,size_t*n){return decode_impl(p,b,y,c,limit,n,1);}
int pl_axis_ex(const uint8_t*p,size_t b,double*x,size_t cap,size_t limit,size_t*n){
 if(!n)return PL_ARGUMENT;*n=0;frame f;int e=complete_frame(p,b,limit,&f,NULL,0);if(e)return e;
 if(!f.axis||f.n>cap||(!x&&f.n))return PL_ARGUMENT;
 for(size_t i=0;i<f.n;i++){uint64_t bits=get(f.axis+8*i,8);memcpy(x+i,&bits,8);}*n=f.n;return PL_OK;
}
