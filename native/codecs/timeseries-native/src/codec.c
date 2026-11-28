/* MIT. Shared byte format, bounded parser, model reconstruction. */
#include "internal.h"
#include "stages.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <float.h>
_Static_assert(sizeof(double)==8 && sizeof(float)==4 && FLT_RADIX==2 && FLT_MANT_DIG==24 && DBL_MANT_DIG==53,"IEEE storage required");
#define LIMIT 10000000u
typedef struct {uint8_t*w;const uint8_t*r;size_t at,n;int error;} cursor;
static void put(cursor*c,uint8_t b){if(c->at==c->n){c->error=1;return;}c->w[c->at++]=b;}
static uint8_t get(cursor*c){if(c->at==c->n){c->error=1;return 0;}return c->r[c->at++];}
static void pv(cursor*c,size_t v){do{uint8_t b=v&127;v>>=7;put(c,(uint8_t)(b|(v?128:0)));}while(v);}
static size_t gv(cursor*c){size_t v=0;for(unsigned i=0;i<4;i++){uint8_t b=get(c);v|=(size_t)(b&127)<<(7*i);if(!(b&128)){if(i && !(b&127))c->error=1;return v;}}c->error=1;return 0;}
static void pd(cursor*c,double v,int small){uint64_t u=0;if(small){float f=(float)v;uint32_t t;memcpy(&t,&f,4);u=t;}else memcpy(&u,&v,8);for(int i=0;i<(small?4:8);i++)put(c,(uint8_t)(u>>(8*i)));}
static double gd(cursor*c,int small){uint64_t u=0;for(int i=0;i<(small?4:8);i++)u|=(uint64_t)get(c)<<(8*i);double v;if(small){uint32_t t=(uint32_t)u;float f;memcpy(&f,&t,4);v=f;}else memcpy(&v,&u,8);if(!isfinite(v)||fabs(v)>1e40)c->error=1;return v;}
static void put64(cursor *c,uint64_t value){for(int i=0;i<8;i++)put(c,(uint8_t)(value>>(8*i)));}
static uint64_t get64(cursor *c){uint64_t value=0;for(int i=0;i<8;i++)value|=(uint64_t)get(c)<<(8*i);return value;}

static double read_f64(cursor *c){uint64_t bits=get64(c);double v;memcpy(&v,&bits,8);return v;}

static void write_time_header(cursor *c,const char *tag,const int64_t *ticks,size_t n){
 for(size_t i=0;i<4;i++)put(c,(uint8_t)tag[i]);
 pv(c,n);
 for(size_t i=0;i<n;i++)put64(c,(uint64_t)ticks[i]);
}

static int read_time_header(cursor *c,const char *tag,int64_t *ticks,size_t minimum,size_t cap,size_t *count){
 if(c->n<5||memcmp(c->r,tag,4))return TS_FORMAT;
 c->at=4;
 size_t n=gv(c);
 if(c->error||n<minimum||n>LIMIT||n>(c->n-c->at)/8)return TS_FORMAT;
 if(n>cap)return TS_CAPACITY;
 for(size_t i=0;i<n;i++){uint64_t bits=get64(c);memcpy(ticks+i,&bits,8);}
 *count=n;
 return TS_OK;
}

static int swing_axis(const int64_t *t,size_t n){
 if(n<2)return 0;
 for(size_t i=1;i<n;i++)if(t[i]<=t[i-1])return 0;
 return (uint64_t)t[n-1]-(uint64_t)t[0]<=INT64_MAX;
}

static ts_model swing_line(int64_t start,float value,int64_t end,double target){
 double a=(target-value)/(double)(end-start);
 return (ts_model){0,a,value-a*(double)start};
}

static double swing_at(ts_model segment,int64_t t){return segment.a*(double)t+segment.b;}

static void swing_emit(cursor *c,size_t count,ts_model model){pv(c,count);pd(c,model.a,0);pd(c,model.b,0);}

size_t ts_swing_time_bound(size_t n){return n>=2&&n<=LIMIT?25*n+8:0;}

int ts_model_values_narrow(const double *x,size_t n,float *out){
 if(!x||!out)return TS_INVALID;
 for(size_t i=0;i<n;i++){
  if(!isfinite(x[i])||fabs(x[i])>FLT_MAX)return TS_INVALID;
  out[i]=(float)x[i];
 }
 return TS_OK;
}

int ts_model_values_widen(const float *x,size_t n,double *out){
 if(!x||!out)return TS_INVALID;
 for(size_t i=0;i<n;i++)out[i]=x[i];
 return TS_OK;
}

static void time_transition(ts_stage_time *total,ts_stage_time *stamp){
 ts_stage_time next=stage_now();
 total->wall_ns+=next.wall_ns-stamp->wall_ns;
 total->cpu_ns+=next.cpu_ns-stamp->cpu_ns;
 *stamp=next;
}

static void emit_time_segment(cursor *c,int swing,size_t length,ts_model model,ts_time_report *report,ts_stage_time *stamp){
 if(report)time_transition(&report->codec,stamp);
 if(swing)swing_emit(c,length,model);
 else{pv(c,length);pd(c,model.a,1);}
 if(report){time_transition(&report->frame,stamp);report->segments++;}
}

int ts_swing_encode_time_staged(const float *x,const int64_t *t,size_t n,double epsilon,uint8_t *b,size_t cap,size_t *w,ts_time_report *report){
 if(report)*report=(ts_time_report){0};
 if(!w)return TS_INVALID;
 *w=0;
 if(!x||!t||!b||!ts_swing_time_bound(n)||!isfinite(epsilon)||epsilon<0||epsilon>FLT_MAX||!swing_axis(t,n))return TS_INVALID;
 float e=(float)epsilon;
 if(!isfinite(x[0]))return TS_INVALID;
 for(size_t i=1;i<n;i++)if(!isfinite(x[i])||!isfinite(x[i]+e)||!isfinite(x[i]-e))return TS_INVALID;
 cursor c={b,NULL,0,cap,0};
 ts_stage_time stamp=report?stage_now():(ts_stage_time){0};
 write_time_header(&c,"SWT1",t,n);
 if(report){report->header_bytes=c.at;time_transition(&report->axis,&stamp);}
 size_t start=0;
 float first=x[0];
 ts_model upper=swing_line(t[0],first,t[1],x[1]+e),lower=swing_line(t[0],first,t[1],x[1]-e);
 for(size_t i=2;i<n;i++){
  double high=swing_at(upper,t[i]),low=swing_at(lower,t[i]);
  if(high<x[i]-e||low>x[i]+e){
   int64_t edge=t[i-1];
   ts_model segment=swing_line(t[start],first,edge,(swing_at(upper,edge)+swing_at(lower,edge))/2);
   emit_time_segment(&c,1,i-1-start,segment,report,&stamp);
   double anchor=swing_at(segment,edge);
   if(!isfinite(anchor)||fabs(anchor)>FLT_MAX)return TS_INVALID;
   start=i-1;first=(float)anchor;
   upper=swing_line(edge,first,t[i],x[i]+e);
   lower=swing_line(edge,first,t[i],x[i]-e);
  }else{
   ts_model candidate=swing_line(t[start],first,t[i],x[i]+e);
   if(high>swing_at(candidate,t[i]))upper=candidate;
   candidate=swing_line(t[start],first,t[i],x[i]-e);
   if(low<swing_at(candidate,t[i]))lower=candidate;
  }
 }
 int64_t end=t[n-1];
 emit_time_segment(&c,1,n-start,swing_line(t[start],first,end,(swing_at(upper,end)+swing_at(lower,end))/2),report,&stamp);
 if(c.error)return TS_CAPACITY;
 *w=c.at;return TS_OK;
}

int ts_swing_decode_time_staged(const uint8_t *b,size_t bytes,float *x,int64_t *t,size_t cap,size_t *n,ts_time_report *report){
 if(report)*report=(ts_time_report){0};
 if(!n)return TS_INVALID;
 *n=0;
 if(!b||!x||!t)return TS_INVALID;
 cursor c={NULL,b,0,bytes,0};
 size_t count;
 ts_stage_time stamp=report?stage_now():(ts_stage_time){0};
 int status=read_time_header(&c,"SWT1",t,2,cap,&count);
 if(status)return status;
 if(!swing_axis(t,count))return TS_FORMAT;
 if(report){report->header_bytes=c.at;time_transition(&report->axis,&stamp);}
 for(size_t i=0;i<count;){
  size_t length=gv(&c);
  double a=read_f64(&c),intercept=read_f64(&c);
  if(c.error||!length||length>count-i||!isfinite(a)||!isfinite(intercept))return TS_FORMAT;
  if(report){time_transition(&report->frame,&stamp);report->segments++;}
  for(size_t j=0;j<length;j++,i++){
   double value=a*(double)t[i]+intercept;
   if(!isfinite(value)||fabs(value)>FLT_MAX)return TS_FORMAT;
   x[i]=(float)value;
  }
  if(report)time_transition(&report->codec,&stamp);
 }
 if(c.at!=bytes)return TS_FORMAT;
 *n=count;return TS_OK;
}

size_t ts_pmc_time_bound(size_t n){return n&&n<=LIMIT?13*n+8:0;}

int ts_pmc_encode_time_staged(const float *x,const int64_t *t,size_t n,double epsilon,uint8_t *b,size_t cap,size_t *w,ts_time_report *report){
 if(report)*report=(ts_time_report){0};
 if(!w)return TS_INVALID;
 *w=0;
 if(!x||!t||!b||!ts_pmc_time_bound(n)||!isfinite(epsilon)||epsilon<0||epsilon>FLT_MAX)return TS_INVALID;
 for(size_t i=0;i<n;i++)if(!isfinite(x[i]))return TS_INVALID;
 cursor c={b,NULL,0,cap,0};
 ts_stage_time stamp=report?stage_now():(ts_stage_time){0};
 write_time_header(&c,"PMT1",t,n);
 if(report){report->header_bytes=c.at;time_transition(&report->axis,&stamp);}
 float e=(float)epsilon,hi=x[0],lo=x[0],value=x[0];
 size_t start=0;
 for(size_t i=1;i<n;i++){
  if(x[i]>hi)hi=x[i];
  if(x[i]<lo)lo=x[i];
  float range=hi-lo;
  if(range<=e)value=hi-range/2.f;
  else{
   emit_time_segment(&c,0,i-start,(ts_model){0,value,0},report,&stamp);
   start=i;hi=lo=value=x[i];
  }
 }
 emit_time_segment(&c,0,n-start,(ts_model){0,value,0},report,&stamp);
 if(c.error)return TS_CAPACITY;
 *w=c.at;return TS_OK;
}

int ts_pmc_decode_time_staged(const uint8_t *b,size_t bytes,float *x,int64_t *t,size_t cap,size_t *n,ts_time_report *report){
 if(report)*report=(ts_time_report){0};
 if(!n)return TS_INVALID;
 *n=0;
 if(!b||!x||!t)return TS_INVALID;
 cursor c={NULL,b,0,bytes,0};
 size_t count;
 ts_stage_time stamp=report?stage_now():(ts_stage_time){0};
 int status=read_time_header(&c,"PMT1",t,1,cap,&count);
 if(status)return status;
 if(report){report->header_bytes=c.at;time_transition(&report->axis,&stamp);}
 for(size_t i=0;i<count;){
  size_t length=gv(&c);
  float value=(float)gd(&c,1);
  if(c.error||!length||length>count-i)return TS_FORMAT;
  if(report){time_transition(&report->frame,&stamp);report->segments++;}
  for(size_t j=0;j<length;j++,i++)x[i]=value;
  if(report)time_transition(&report->codec,&stamp);
 }
 if(c.at!=bytes)return TS_FORMAT;
 *n=count;return TS_OK;
}

int ts_swing_encode_time(const float *x,const int64_t *t,size_t n,double epsilon,uint8_t *b,size_t cap,size_t *w){
 return ts_swing_encode_time_staged(x,t,n,epsilon,b,cap,w,NULL);
}
int ts_swing_decode_time(const uint8_t *b,size_t bytes,float *x,int64_t *t,size_t cap,size_t *n){
 return ts_swing_decode_time_staged(b,bytes,x,t,cap,n,NULL);
}
int ts_pmc_encode_time(const float *x,const int64_t *t,size_t n,double epsilon,uint8_t *b,size_t cap,size_t *w){
 return ts_pmc_encode_time_staged(x,t,n,epsilon,b,cap,w,NULL);
}
int ts_pmc_decode_time(const uint8_t *b,size_t bytes,float *x,int64_t *t,size_t cap,size_t *n){
 return ts_pmc_decode_time_staged(b,bytes,x,t,cap,n,NULL);
}

size_t ts_bound(size_t n){return n<=LIMIT?17*n+16:0;}
static size_t power(size_t n){size_t p=1;while(p<n)p*=2;return p;}
static size_t keep(int a,size_t m,size_t p){return a==TS_PAA?(m+7)/8:a==TS_DFT?2*((p/2+1+7)/8):(p+7)/8;}
int ts_encode_fixed(const ts_kernels *k,int a,const double *x,size_t n,double eps,uint8_t *b,size_t cap,size_t *w,ts_stage_report *report){
 if(report)*report=(ts_stage_report){0};
 if(!w)return TS_INVALID;
 *w=0;
 if(a<1||a>11||n>LIMIT||(!x&&n)||!b||!isfinite(eps)||eps<0||eps>1e20||(a==TS_SOFT&&eps==0))return TS_INVALID;
 for(size_t i=0;i<n;i++)if(!isfinite(x[i])||fabs(x[i])>1e20)return TS_INVALID;
 ts_stage_time stamp=stage_start(report);
 cursor c={b,0,0,cap,0};put(&c,(uint8_t)a);pv(&c,n);
 if(report)stage_add(&report->frame,stamp);
 if(a==TS_PMC||a==TS_SWING){
  size_t model_bytes=n*sizeof(ts_model);
  ts_model *models=n?malloc(model_bytes):NULL;
  if(n&&!models)return TS_MEMORY;
  size_t count=0;
  stamp=stage_start(report);
  int err=k->models(a,x,n,eps,models,&count);
  if(report)stage_add(&report->codec,stamp);
  if(err){free(models);return err;}
  stamp=stage_start(report);
  for(size_t i=0;i<count;i++){
   pv(&c,models[i].length);pd(&c,models[i].a,a==TS_PMC);
   if(a==TS_SWING)pd(&c,models[i].b,0);
  }
  if(report){
   report->workspace_bytes=model_bytes;
   report->coefficient_bytes=report->retained_bytes=count*sizeof(*models);
   stage_add(&report->frame,stamp);
  }
  free(models);
 }else{
  double padding[256];
  for(size_t start=0;start<n;start+=256){
   size_t m=n-start<256?n-start:256,p=a==TS_PAA?m:power(m),retained=0;
   const double *input=x+start;
   if(p!=m){
    stamp=stage_start(report);
    memcpy(padding,input,m*sizeof(double));
    memset(padding+m,0,(p-m)*sizeof(double));
    input=padding;
    if(report){
     report->adapted_bytes+=m*sizeof(double);
     report->workspace_bytes=sizeof(padding);
     stage_add(&report->prepare,stamp);
    }
   }
   stamp=stage_start(report);
   double coeff[512]={0};
   uint8_t selected[256]={0};
   k->transform(a==TS_HARD||a==TS_SOFT?TS_DWT:a,input,p,coeff,0);
   if(a==TS_WP){
    for(size_t j=0;j<(p+7)/8;j++){
     size_t best=p;
     for(size_t t=0;t<p;t++)if(!selected[t]&&(best==p||fabs(coeff[t])>fabs(coeff[best])))best=t;
     selected[best]=1;
    }
   }else if(a==TS_HARD||a==TS_SOFT){
    double sparse[256]={0};sparse[0]=coeff[0];
    int err=k->threshold(coeff+1,p-1,eps,a==TS_SOFT,sparse+1);
    if(err)return err;
    memcpy(coeff,sparse,p*sizeof(double));
   }
   if(report)stage_add(&report->codec,stamp);
   stamp=stage_start(report);
   if(a==TS_WP){
    for(size_t j=0;j<p;j++)if(selected[j]){put(&c,(uint8_t)j);pd(&c,coeff[j],0);retained++;}
   }else if(a==TS_HARD||a==TS_SOFT){
    for(size_t base=0;base<p;base+=8){
     uint8_t mask=0;
     for(size_t bit=0;bit<8&&base+bit<p;bit++)if(coeff[base+bit]!=0)mask|=(uint8_t)(1u<<bit);
     put(&c,mask);
    }
    for(size_t j=0;j<p;j++)if(coeff[j]!=0){pd(&c,coeff[j],0);retained++;}
   }else if(a==TS_HARTLEY){
    size_t cut=(p+15)/16;if(cut>p/2)cut=p/2;
    for(size_t j=0;j<p;j++)if(j<=cut||j>=p-cut){pd(&c,coeff[j],0);retained++;}
   }else{
    retained=keep(a,m,p);
    for(size_t j=0;j<retained;j++)pd(&c,coeff[j],0);
   }
   if(report){
    report->retained_bytes+=retained*sizeof(double);
    report->coefficient_bytes+=(a==TS_PAA?retained:a==TS_DFT?2*(p/2+1):p)*sizeof(double);
    stage_add(&report->frame,stamp);
   }
  }
 }
 if(c.error)return TS_CAPACITY;
 *w=c.at;
 return TS_OK;
}

int ts_decode_fixed(const ts_kernels *k,const uint8_t *b,size_t bytes,double *x,size_t cap,size_t max,size_t *n,ts_stage_report *report){
 if(report)*report=(ts_stage_report){0};
 if(!n)return TS_INVALID;
 *n=0;
 if(!b||bytes<2)return TS_FORMAT;
 ts_stage_time stamp=stage_start(report);
 cursor c={0,b,0,bytes,0};int a=get(&c);size_t count=gv(&c);
 if(a<1||a>11||c.error||count>LIMIT||count>max)return TS_FORMAT;
 if(count>cap||(!x&&count))return TS_CAPACITY;
 if(report)stage_add(&report->frame,stamp);
 if(a==TS_PMC||a==TS_SWING){
  for(size_t i=0;i<count;){
   stamp=stage_start(report);
   size_t len=gv(&c);
   if(!len||len>count-i)return TS_FORMAT;
   double v=gd(&c,a==TS_PMC),b0=a==TS_SWING?gd(&c,0):0;
   if(c.error)return TS_FORMAT;
   if(report){
    stage_add(&report->frame,stamp);
    report->coefficient_bytes+=sizeof(ts_model);
    report->retained_bytes+=a==TS_PMC?sizeof(float):2*sizeof(double);
   }
   stamp=stage_start(report);
   for(size_t j=0;j<len;j++){
    double value=a==TS_PMC?v:v*(double)(i+j)+b0;
    if(!isfinite(value)||(a==TS_SWING&&fabs(value)>FLT_MAX))return TS_FORMAT;
    x[i+j]=a==TS_SWING?(double)(float)value:value;
   }
   if(report)stage_add(&report->codec,stamp);
   i+=len;
  }
 }else{
  double padded_output[256];
  for(size_t start=0;start<count;start+=256){
   size_t m=count-start<256?count-start:256,p=a==TS_PAA?m:power(m),retained=0;
   stamp=stage_start(report);
   double coeff[512]={0};
   if(a==TS_WP){
    int prev=-1;
    retained=(p+7)/8;
    for(size_t j=0;j<retained;j++){
     int index=get(&c);
     if(c.error||index<=prev||(size_t)index>=p)return TS_FORMAT;
     prev=index;coeff[index]=gd(&c,0);
    }
   }else if(a==TS_HARD||a==TS_SOFT){
    uint8_t mask[32]={0};
    for(size_t j=0;j<(p+7)/8;j++)mask[j]=get(&c);
    if(p<8&&(mask[0]>>p))return TS_FORMAT;
    for(size_t j=0;j<p;j++)if(mask[j/8]&(1u<<(j%8))){
     coeff[j]=gd(&c,0);
     if(coeff[j]==0)return TS_FORMAT;
     retained++;
    }
   }else if(a==TS_HARTLEY){
    size_t cut=(p+15)/16;if(cut>p/2)cut=p/2;
    for(size_t j=0;j<p;j++)if(j<=cut||j>=p-cut){coeff[j]=gd(&c,0);retained++;}
   }else{
    retained=keep(a,m,p);
    for(size_t j=0;j<retained;j++)coeff[j]=gd(&c,0);
   }
   if(c.error)return TS_FORMAT;
   if(report){
    stage_add(&report->frame,stamp);
    report->retained_bytes+=retained*sizeof(double);
    report->coefficient_bytes+=(a==TS_PAA?retained:a==TS_DFT?2*(p/2+1):p)*sizeof(double);
    report->workspace_bytes=sizeof(coeff);
   }
   stamp=stage_start(report);
   double *output=p!=m?padded_output:x+start;
   k->transform(a==TS_HARD||a==TS_SOFT?TS_DWT:a,coeff,p,output,1);
   for(size_t j=0;j<m;j++)if(!isfinite(output[j]))return TS_FORMAT;
   if(report)stage_add(&report->codec,stamp);
   if(p!=m){
    stamp=stage_start(report);
    memcpy(x+start,output,m*sizeof(double));
    if(report){
     stage_add(&report->prepare,stamp);
     report->adapted_bytes+=m*sizeof(double);
    }
   }
  }
 }
 if(c.error||c.at!=bytes)return TS_FORMAT;
 *n=count;
 return TS_OK;
}

int ts_encode(const ts_kernels*k,int a,const double*x,size_t n,double e,uint8_t*b,size_t cap,size_t*w){
 return ts_encode_fixed(k,a,x,n,e,b,cap,w,NULL);
}
int ts_decode(const ts_kernels*k,const uint8_t*b,size_t len,double*x,size_t cap,size_t max,size_t*n){
 return ts_decode_fixed(k,b,len,x,cap,max,n,NULL);
}

int ts_transform_full(const ts_kernels*k,int a,int inverse,const double*x,size_t input_count,size_t n,double*y,size_t cap,size_t*w){
 if(!w)return TS_INVALID;*w=0;
 if((a!=TS_DFT&&a!=TS_DCT&&a!=TS_DWT&&a!=TS_WP&&a!=TS_DST&&a!=TS_HARTLEY)||(inverse!=0&&inverse!=1)||!n||n>256||(n&(n-1)))return TS_INVALID;
 size_t frequency=a==TS_DFT?2*(n/2+1):n,in=inverse?frequency:n,out=inverse?n:frequency;
 if(input_count!=in||!x||!y)return TS_INVALID;if(cap<out)return TS_CAPACITY;
 for(size_t j=0;j<in;j++)if(!isfinite(x[j])||fabs(x[j])>1e40)return TS_INVALID;
 k->transform(a,x,n,y,inverse);for(size_t j=0;j<out;j++)if(!isfinite(y[j]))return TS_INVALID;*w=out;return TS_OK;
}
