#ifdef TSCB_INSTRUMENT
#include "counters.h"
static BB_INSTRUMENT_TLS struct {
    uint64_t total_values, retained_coefficients, discarded_coefficients;
} last_instrument;
BB_INSTRUMENT_GETTER("{" BB_INSTRUMENT_FIELD(total_values) "," BB_INSTRUMENT_FIELD(retained_coefficients) "," BB_INSTRUMENT_FIELD(discarded_coefficients) "}",
    last_instrument.total_values, last_instrument.retained_coefficients, last_instrument.discarded_coefficients)
#endif
/* Configurable profiles over the existing numerical algorithms. */
#include "internal.h"
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <float.h>
#include "stages.h"
#ifdef TS_C_ONLY
#define TS_ENCODE_MODEL(cpp,...) ts_c_encode(__VA_ARGS__)
#define TS_DECODE_MODEL(cpp,...) ts_c_decode(__VA_ARGS__)
#else
#define TS_ENCODE_MODEL(cpp,...) ((cpp)?ts_cpp_encode(__VA_ARGS__):ts_c_encode(__VA_ARGS__))
#define TS_DECODE_MODEL(cpp,...) ((cpp)?ts_cpp_decode(__VA_ARGS__):ts_c_decode(__VA_ARGS__))
#endif
#define TS_LIMIT 10000000u
static size_t pow2(size_t n){size_t p=1;while(p<n)p*=2;return p;}
static int istransform(int a){return a==3||a==4||a==5||a==7||a==10||a==11;}
static int depth_for(int a,size_t n,int requested){int max=0;for(size_t p=n;p>1;p/=2)max++;if(requested<0)return a==7?(max<3?max:3):max;return requested<max?requested:max;}
int ts_transform_config_impl(int cpp,int a,int inv,const double*x,size_t in,size_t n,int norm,int level,double*y,size_t cap,size_t*w){
 if(!w)return TS_INVALID;*w=0;
 if(!istransform(a)||(inv!=0&&inv!=1)||!n||n>65536||(n&(n-1))||norm<0||norm>2||level< -1||level>16||((a==5||a==7)&&norm!=1))return TS_INVALID;
 size_t freq=a==3?2*(n/2+1):n,ni=inv?freq:n,no=inv?n:freq;if(!x||!y||in!=ni)return TS_INVALID;if(cap<no)return TS_CAPACITY;
 for(size_t j=0;j<in;j++)if(!isfinite(x[j])||fabs(x[j])>1e40)return TS_INVALID;
 double*input=(double*)malloc(ni*sizeof(double));if(!input)return TS_MEMORY;memcpy(input,x,ni*sizeof(double));
 /* Native base DCT is orthonormal; DST/DFT/Hartley use backward. */
 if(inv){
  if(a==4){for(size_t j=0;j<n;j++){double factor=norm==1?1.:sqrt(2.*n)*(j?1.:sqrt(2.));if(norm==2)factor/=2.*n;input[j]/=factor;}}
  else if(a==10&&norm!=0){for(size_t j=0;j<n;j++)input[j]*=norm==2?2.*n:sqrt(2.*n)*(j==0?sqrt(2.):1.);}
  else if((a==3||a==11)&&norm!=0){double f=norm==1?sqrt((double)n):(double)n;for(size_t j=0;j<ni;j++)input[j]*=f;}
 }
 int rc;
#ifdef TS_C_ONLY
 rc=ts_c_extended_kernel(a,input,n,y,inv,depth_for(a,n,level));
#else
 rc=cpp?ts_cpp_extended_kernel(a,input,n,y,inv,depth_for(a,n,level)):ts_c_extended_kernel(a,input,n,y,inv,depth_for(a,n,level));
#endif
 free(input);if(rc)return rc;
 if(!inv){
  if(a==4){for(size_t j=0;j<n;j++){double factor=norm==1?1.:sqrt(2.*n)*(j?1.:sqrt(2.));if(norm==2)factor/=2.*n;y[j]*=factor;}}
  else if(a==10&&norm!=0){for(size_t j=0;j<n;j++)y[j]/=norm==2?2.*n:sqrt(2.*n)*(j==0?sqrt(2.):1.);}
  else if((a==3||a==11)&&norm!=0){double f=norm==1?sqrt((double)n):(double)n;for(size_t j=0;j<no;j++)y[j]/=f;}
 }
 for(size_t j=0;j<no;j++)if(!isfinite(y[j])||fabs(y[j])>1e40)return TS_INVALID;*w=no;return TS_OK;
}
ts_options ts_defaults(int a){ts_options o={256,.125,-1,(a==4||a==5||a==7||a==8||a==9)?1:0,.001};return o;}
size_t ts_bound_ex(size_t n){return n<=TS_LIMIT?64+64*n:0;}
static void put32(uint8_t*p,uint32_t v){for(int i=0;i<4;i++)p[i]=(uint8_t)(v>>(8*i));}
static uint32_t get32(const uint8_t*p){uint32_t v=0;for(int i=0;i<4;i++)v|=(uint32_t)p[i]<<(8*i);return v;}
static void putf(uint8_t*p,double v){uint64_t u;memcpy(&u,&v,8);for(int i=0;i<8;i++)p[i]=(uint8_t)(u>>(8*i));}
static double getf(const uint8_t*p){uint64_t u=0;double v;for(int i=0;i<8;i++)u|=(uint64_t)p[i]<<(8*i);memcpy(&v,&u,8);return v;}
typedef struct{double magnitude;uint32_t index;}ranked;
static int ranking(const void*l,const void*r){const ranked*a=l,*b=r;if(a->magnitude!=b->magnitude)return a->magnitude>b->magnitude?-1:1;return a->index<b->index?-1:a->index>b->index;}
static int options(int a,const ts_options*o,double epsilon_max){return a>=1&&a<=11&&o&&o->block_size&&o->block_size<=65536&&isfinite(o->keep_fraction)&&o->keep_fraction>=0&&o->keep_fraction<=1&&o->level>= -1&&o->level<=16&&o->norm>=0&&o->norm<=2&&isfinite(o->epsilon)&&o->epsilon>=0&&o->epsilon<=epsilon_max&&(!(a==5||a==7||a==8||a==9)||o->norm==1);}
enum { FRAME_PADDED=1, FRAME_HAAR=2, FRAME_SPECTRUM=11, FRAME_DST_ORTHOGONAL=12, FRAME_PAA_SEGMENTS=13,
       FRAME_SPECTRUM_F32=14, FRAME_DST_ORTHOGONAL_F32=15, FRAME_HAAR_F32=16 };
static int isspectrum(int a){return a==TS_DFT||a==TS_DST||a==TS_HARTLEY;}

static void select_spectrum(int a,size_t n,double fraction,uint8_t *selected){
 if(a==TS_HARTLEY){
  size_t cut=(size_t)ceil(n*fraction/2);
  if(cut>n/2)cut=n/2;
  for(size_t j=0;j<n;j++)selected[j]=j<=cut||j>=n-cut;
 }else{
  size_t retain=a==TS_DFT?2*(size_t)ceil((n/2+1)*fraction):(size_t)ceil(n*fraction);
  memset(selected,1,retain);
 }
}

static int ishaar(int a){return a==5||a==7||a==8||a==9;}

static double haar_epsilon_max(int a,int binary32){
 return a==TS_HARD||a==TS_SOFT?(binary32?FLT_MAX:DBL_MAX):1e20;
}

static size_t haar_workspace(int a,size_t n,const ts_options *o,int boundary,size_t entry,size_t *bound){
 size_t full=n/o->block_size,tail=n%o->block_size,alloc=1,body=0;
 for(int i=0;i<2;i++){
  size_t copies=i==0?full:(tail!=0),rows=i==0?o->block_size:tail;
  if(!copies)continue;
  ts_haar_layout shape;
  if(ts_haar_shape(rows,o->level,a==7,boundary,&shape))return 0;
  if(shape.count>alloc)alloc=shape.count;
  size_t k=a==5||a==7?(size_t)ceil(shape.count*o->keep_fraction):shape.count;
  size_t bytes=16+entry*k;
  if(copies>(UINT32_MAX-body)/bytes)return 0;
  body+=copies*bytes;
 }
 if(bound)*bound=40+body;
 return alloc;
}

static size_t haar_bound(int a,size_t n,const ts_options *o,int boundary,size_t entry){
 size_t bound=0;
 if(ishaar(a)&&options(a,o,haar_epsilon_max(a,entry==8))&&n<=TS_LIMIT&&boundary>=0&&boundary<=TS_HAAR_ANTIREFLECT)
  haar_workspace(a,n,o,boundary,entry,&bound);
 return bound;
}

size_t ts_haar_bound(int a,size_t n,const ts_options *o,int boundary){return haar_bound(a,n,o,boundary,12);}
size_t ts_haar_bound_f32(int a,size_t n,const ts_options *o,int boundary){return haar_bound(a,n,o,boundary,8);}

static void paa_forward(const double *input,size_t rows,size_t segments,double *coeff){
 if(rows%segments==0){
  size_t len=rows/segments;
  for(size_t j=0;j<segments;j++){
   double value=0.;
   for(size_t i=j*len;i<(j+1)*len;i++)value+=input[i];
   coeff[j]=value/len;
  }
 }else{
  double width=(double)rows/segments,sum=0.;
  size_t index=0;
  for(size_t j=0;j+1<segments;j++){
   double boundary=(j+1)*width-1;
   while(index<boundary)sum+=input[index++];
   double delta=boundary-(size_t)boundary;
   sum+=delta*input[index];
   coeff[j]=sum/width;
   sum=(1-delta)*input[index++];
  }
  while(index<rows)sum+=input[index++];
  coeff[segments-1]=sum/width;
 }
}

static void paa_inverse(const double *coeff,size_t segments,size_t rows,double *out){
 double width=(double)rows/segments;
 for(size_t i=0;i<rows;i++){
  double value=0.;
  size_t j=(size_t)(i/width);
  for(;j<segments&&j*width<i+1.;j++){
   double lo=fmax(i,j*width),hi=fmin(i+1.,(j+1)*width);
   if(hi>lo)value+=(hi-lo)*coeff[j];
  }
  out[i]=value;
 }
}

static void paa_inverse_counted(const double *coeff,size_t segments,size_t rows,double *out){
 /* Express row and segment edges in the same integer units. */
 for(size_t i=0;i<rows;i++){
  uint64_t start=(uint64_t)i*segments;
  size_t first=start/rows;
  size_t left=rows-start%rows;
  if(left>=segments)out[i]=coeff[first];
  else out[i]=((double)left/segments)*coeff[first]+((double)(segments-left)/segments)*coeff[first+1];
 }
}

size_t ts_paa_bound(size_t rows,size_t block,size_t segments){
 if(!rows||rows>TS_LIMIT||!block||block>TS_LIMIT||!segments||segments>block)return 0;
 size_t tail=rows%block;
 if((tail&&segments>tail)||segments>rows)return 0;
 return 40+(rows/block+(tail!=0))*(16+12*segments);
}

static int encode_paa(const double *x,size_t rows,size_t block,size_t segments,uint8_t *out,size_t cap,size_t *written,ts_stage_report *report){
 if(!written)return TS_INVALID;
 *written=0;
 size_t bound=ts_paa_bound(rows,block,segments);
 if(!x||!out||!bound)return TS_INVALID;
 if(cap<bound)return TS_CAPACITY;
 for(size_t i=0;i<rows;i++)if(!isfinite(x[i]))return TS_INVALID;
 double *coeff=malloc(segments*sizeof(double));
 if(!coeff)return TS_MEMORY;
 size_t at=40;
 for(size_t start=0;start<rows;start+=block){
  size_t m=rows-start<block?rows-start:block;
  ts_stage_time stamp=stage_start(report);
  paa_forward(x+start,m,segments,coeff);
  for(size_t j=0;j<segments;j++)if(!isfinite(coeff[j])){free(coeff);return TS_INVALID;}
  if(report){
   stage_add(&report->codec,stamp);
   report->retained_bytes+=segments*sizeof(double);
  }
  stamp=stage_start(report);
  put32(out+at,m);put32(out+at+4,m);put32(out+at+8,segments);put32(out+at+12,segments);at+=16;
  for(size_t j=0;j<segments;j++){put32(out+at,j);putf(out+at+4,coeff[j]);at+=12;}
  if(report)stage_add(&report->frame,stamp);
 }
 free(coeff);
 ts_stage_time stamp=stage_start(report);
 memcpy(out,"TSF2",4);put32(out+4,TS_PAA);put32(out+8,rows);put32(out+12,FRAME_PAA_SEGMENTS);
 put32(out+16,block);put32(out+20,segments);put32(out+24,0);putf(out+28,0.);put32(out+36,at-40);
#ifdef TSCB_INSTRUMENT
 last_instrument.total_values = rows;
 last_instrument.retained_coefficients = (1 + (rows - 1) / block) * segments;
 last_instrument.discarded_coefficients = 0;
#endif
 *written=at;
 if(report){
  stage_add(&report->frame,stamp);
  report->coefficient_bytes=report->retained_bytes;
 }
 return TS_OK;
}

int ts_c_encode_paa(const double *x,size_t rows,size_t block,size_t segments,uint8_t *out,size_t cap,size_t *written){
 return encode_paa(x,rows,block,segments,out,cap,written,NULL);
}
int ts_c_encode_paa_staged(const double *x,size_t rows,size_t block,size_t segments,uint8_t *out,size_t cap,
                           size_t *written,ts_stage_report *report){
 *report=(ts_stage_report){0};
 return encode_paa(x,rows,block,segments,out,cap,written,report);
}

static int decode_paa(const uint8_t *b,size_t bytes,double *x,size_t cap,size_t max,size_t *n,ts_stage_report *report,ts_stage_time stamp){
 size_t rows=get32(b+8),block=get32(b+16),segments=get32(b+20);
 size_t bound=ts_paa_bound(rows,block,segments);
 if(get32(b+4)!=TS_PAA||rows>max||!bound||bound!=bytes||get32(b+36)!=bytes-40)return TS_FORMAT;
 if(!x||rows>cap)return TS_CAPACITY;
 double *coeff=malloc(segments*sizeof(double));
 if(!coeff)return TS_MEMORY;
 if(report){
  stage_add(&report->frame,stamp);
  report->workspace_bytes=segments*sizeof(double);
 }
 size_t at=40;
 int result=TS_FORMAT;
 for(size_t start=0;start<rows;start+=block){
  size_t m=rows-start<block?rows-start:block;
  stamp=stage_start(report);
  if(get32(b+at)!=m||get32(b+at+4)!=m||get32(b+at+8)!=segments||get32(b+at+12)!=segments)goto done;
  at+=16;
  for(size_t j=0;j<segments;j++){
   double value=getf(b+at+4);
   if(get32(b+at)!=j||!isfinite(value))goto done;
   coeff[j]=value;at+=12;
  }
  if(report){
   stage_add(&report->frame,stamp);
   report->retained_bytes+=segments*sizeof(double);
  }
  stamp=stage_start(report);
  paa_inverse_counted(coeff,segments,m,x+start);
  for(size_t i=0;i<m;i++)if(!isfinite(x[start+i]))goto done;
  if(report)stage_add(&report->codec,stamp);
 }
 if(report)report->coefficient_bytes=report->retained_bytes;
 *n=rows;
 result=TS_OK;
 done:free(coeff);return result;
}

static int encode_ex(int cpp,int a,const void*values,size_t n,const ts_options*o,uint8_t*out,size_t cap,size_t*w,int frame_mode,ts_stage_report *report){
 const double*x=values;
 const float*xf=values;
 int haar32=frame_mode>=FRAME_HAAR_F32;
 int binary32=haar32||frame_mode==FRAME_SPECTRUM_F32||frame_mode==FRAME_DST_ORTHOGONAL_F32;
 size_t width=binary32?sizeof(float):sizeof(double),entry=4+width;
 int spectrum=isspectrum(a)&&frame_mode>=FRAME_SPECTRUM;
 int boundary=haar32?frame_mode-FRAME_HAAR_F32:frame_mode>=FRAME_HAAR&&!spectrum?frame_mode-FRAME_HAAR:-1;
 double epsilon_max=boundary>=0?haar_epsilon_max(a,binary32):1e20;
 if(!w)return TS_INVALID;*w=0;if(!options(a,o,epsilon_max)||(boundary<0&&a==9&&o->epsilon==0)||n>TS_LIMIT||(!x&&n)||!out)return TS_INVALID;
 for(size_t i=0;i<n;i++){double v=binary32?xf[i]:x[i];if(!isfinite(v)||(!spectrum&&boundary<0&&a!=TS_PAA&&fabs(v)>1e20))return TS_INVALID;}
 /* Models keep their original implicit-x codec, now with explicit config identity. */
 if(a==TS_PMC||a==TS_SWING){
  if(cap<40)return TS_CAPACITY;
  size_t used=0;
  int rc=report?ts_c_encode_fixed(a,x,n,o->epsilon,out+40,cap-40,&used,report)
               :TS_ENCODE_MODEL(cpp,a,x,n,o->epsilon,out+40,cap-40,&used);
  if(rc)return rc;
  ts_stage_time stamp=stage_start(report);
  memcpy(out,"TSF2",4);put32(out+4,a);put32(out+8,n);put32(out+12,0);
  put32(out+16,o->block_size);put32(out+20,(uint32_t)(o->level+1));put32(out+24,o->norm);
  putf(out+28,o->keep_fraction);put32(out+36,used);*w=40+used;
  if(report)stage_add(&report->frame,stamp);
  return TS_OK;
 }
 if(cap<40)return TS_CAPACITY;
 ts_stage_time stamp=stage_start(report);
 size_t alloc=spectrum?o->block_size+2:boundary<0?2*pow2(o->block_size)+2:haar_workspace(a,n,o,boundary,entry,NULL);
 if(!alloc)return TS_INVALID;
 int needs_input=!spectrum&&a!=TS_PAA;
 void*input=needs_input?malloc(alloc*width):NULL;
 if(report&&input){
  report->workspace_bytes=alloc*width;
  stage_add(&report->prepare,stamp);
 }
 void*work=boundary<0?NULL:malloc(alloc*width);uint8_t*selected=calloc(alloc,1);ranked*rank=a==TS_WP?malloc(alloc*sizeof(ranked)):NULL;int rc=TS_MEMORY;size_t at=40;
 void*storage=calloc(alloc,width);double*coeff=storage;float*coeff32=storage;
 if((needs_input&&!input)||!coeff||!selected||(a==TS_WP&&!rank)||(boundary>=0&&!work))goto done;
#ifdef TSCB_INSTRUMENT
 uint64_t retained = 0, discarded = 0;
#endif
 for(size_t start=0;start<n;start+=o->block_size){
  size_t m=n-start<o->block_size?n-start:o->block_size,p=a==TS_PAA||spectrum?m:pow2(m),total=a==TS_DFT?2*(p/2+1):p,k=0;
  if(needs_input){
   stamp=stage_start(report);
   memset(input,0,alloc*width);memcpy(input,binary32?(const void*)(xf+start):x+start,m*width);
   if(report)stage_add(&report->prepare,stamp);
  }
  stamp=stage_start(report);
  memset(storage,0,alloc*width);memset(selected,0,alloc);
  if(spectrum){
   rc=binary32?ts_spectrum_transform_f32(a,0,xf+start,m,o->norm,frame_mode==FRAME_DST_ORTHOGONAL_F32,coeff32)
              :ts_spectrum_transform(a,0,x+start,m,o->norm,frame_mode==FRAME_DST_ORTHOGONAL,coeff);
   if(rc)goto done;
   select_spectrum(a,m,o->keep_fraction,selected);
  }else if(boundary>=0){
   ts_haar_layout shape;ts_haar_shape(m,o->level,a==7,boundary,&shape);
   p=m;total=shape.count;
   if(binary32)ts_haar_forward_f32(a==7,&shape,boundary,input,coeff32,work);
   else ts_haar_forward(a==7,&shape,boundary,input,coeff,work);
   if(a==7){
    size_t retain=(size_t)ceil(total*o->keep_fraction);
    for(size_t j=0;j<total;j++){
     double magnitude=binary32?fabsf(coeff32[j]):fabs(coeff[j]);
     if(isnan(magnitude)){rc=TS_INVALID;goto done;}
     rank[j]=(ranked){magnitude,(uint32_t)j};
    }
    qsort(rank,total,sizeof(ranked),ranking);
    for(size_t j=0;j<retain;j++)selected[rank[j].index]=1;
   }else if(a==5){
    size_t retain=(size_t)ceil(total*o->keep_fraction);
    memset(selected,1,retain);
   }else{
    size_t approximation=shape.length[shape.depth];
    for(size_t j=0;j<total;j++){
     if(binary32){
      float v=coeff32[j],epsilon=(float)o->epsilon;
      if(j>=approximation){
       if(a==8){if(fabsf(v)<epsilon)v=0;}
       else if(v!=0)v*=fmaxf(0.f,1.f-epsilon/fabsf(v));
       else if(epsilon==0){rc=TS_INVALID;goto done;}
      }
      coeff32[j]=v;selected[j]=v!=0;
      continue;
     }
     double v=coeff[j];
     if(j>=approximation){
      if(a==8){if(fabs(v)<o->epsilon)v=0;}
      else if(v!=0)v*=fmax(0.,1-o->epsilon/fabs(v));
      else if(o->epsilon==0){rc=TS_INVALID;goto done;}
     }
     coeff[j]=v;selected[j]=v!=0;
    }
   }
  }else if(a==TS_PAA){
   total=(size_t)fmax(1.,ceil(m*o->keep_fraction));
   paa_forward(x+start,m,total,coeff);
   memset(selected,1,total);
  }else{
   int transform=(a==8||a==9)?5:a;size_t got=0;rc=ts_transform_config_impl(cpp,transform,0,input,p,p,o->norm,o->level,coeff,alloc,&got);if(rc)goto done;
   if(a==8||a==9){size_t approximation=p>>(size_t)depth_for(5,p,o->level);for(size_t j=0;j<p;j++){double v=coeff[j];if(j>=approximation){if(a==8){if(fabs(v)<o->epsilon)v=0;}else v=fabs(v)==0?copysign(0.,v):v*fmax(0.,1-o->epsilon/fabs(v));}coeff[j]=v;selected[j]=v!=0;}}
   else if(a==7){size_t retain=(size_t)ceil(p*o->keep_fraction);for(size_t j=0;j<p;j++)rank[j]=(ranked){fabs(coeff[j]),(uint32_t)j};qsort(rank,p,sizeof(ranked),ranking);for(size_t j=0;j<retain;j++)selected[rank[j].index]=1;}
   else select_spectrum(a,p,o->keep_fraction,selected);
  }
  for(size_t j=0;j<total;j++)if(selected[j]){
   if((spectrum||boundary>=0||a==TS_PAA)&&!(binary32?isfinite(coeff32[j]):isfinite(coeff[j]))){rc=TS_INVALID;goto done;}
   k++;
  }
  if(report){
   stage_add(&report->codec,stamp);
   report->coefficient_bytes+=total*width;
   report->retained_bytes+=k*width;
  }
#ifdef TSCB_INSTRUMENT
  retained += k;
  discarded += total - k;
#endif
  stamp=stage_start(report);
  size_t bytes=16+entry*k;if(at>cap||bytes>cap-at){rc=TS_CAPACITY;goto done;}put32(out+at,m);put32(out+at+4,p);put32(out+at+8,total);put32(out+at+12,k);at+=16;
  for(size_t j=0;j<total;j++)if(selected[j]){put32(out+at,j);
   if(binary32){uint32_t bits;memcpy(&bits,coeff32+j,4);put32(out+at+4,bits);}
   else putf(out+at+4,coeff[j]);
   at+=entry;}
  if(report)stage_add(&report->frame,stamp);
 }
 stamp=stage_start(report);
 memcpy(out,"TSF2",4);put32(out+4,a);put32(out+8,n);put32(out+12,frame_mode);put32(out+16,o->block_size);put32(out+20,(uint32_t)(o->level+1));put32(out+24,o->norm);putf(out+28,o->keep_fraction);put32(out+36,at-40);*w=at;rc=TS_OK;
 if(report)stage_add(&report->frame,stamp);
#ifdef TSCB_INSTRUMENT
 last_instrument.total_values = n;
 last_instrument.retained_coefficients = retained;
 last_instrument.discarded_coefficients = discarded;
#endif
 done:free(input);free(storage);free(work);free(selected);free(rank);return rc;
}
static int decode_ex(int cpp,const uint8_t*b,size_t bytes,void*values,size_t cap,size_t max,size_t*n,int binary32,int only_haar,ts_stage_report *report){
 ts_stage_time stamp=stage_start(report);
 double*x=values;float*xf=values;
 size_t width=binary32?sizeof(float):sizeof(double),entry=4+width;
 if(!n)return TS_INVALID;*n=0;if(!b||bytes<40||memcmp(b,"TSF2",4))return TS_FORMAT;
 if(!binary32&&get32(b+12)==FRAME_PAA_SEGMENTS)return decode_paa(b,bytes,x,cap,max,n,report,stamp);
 uint32_t aid=get32(b+4),lev=get32(b+20),norm=get32(b+24);if(aid<1||aid>11||lev>17||norm>2)return TS_FORMAT;int a=(int)aid;size_t count=get32(b+8),mode=get32(b+12);ts_options o={get32(b+16),getf(b+28),(int)lev-1,(int)norm,a==9?1.:0.};
 if(!options(a,&o,1e20)||count>TS_LIMIT||count>max||bytes-40!=get32(b+36))return TS_FORMAT;if(count>cap||(!x&&count))return TS_CAPACITY;
 if(a==TS_PMC||a==TS_SWING){
  if(binary32||mode||bytes<41||b[40]!=a)return TS_FORMAT;
  ts_stage_time outer={0};
  if(report)stage_add(&outer,stamp);
  size_t got=0;
  int rc=report?ts_c_decode_fixed(b+40,bytes-40,x,cap,max,&got,report)
               :TS_DECODE_MODEL(cpp,b+40,bytes-40,x,cap,max,&got);
  if(rc||got!=count)return TS_FORMAT;
  *n=count;
  if(report){report->frame.wall_ns+=outer.wall_ns;report->frame.cpu_ns+=outer.cpu_ns;}
  return TS_OK;
 }
 unsigned haar_base=binary32?FRAME_HAAR_F32:FRAME_HAAR;
 int haar=ishaar(a)&&mode>=haar_base&&mode<=haar_base+TS_HAAR_ANTIREFLECT;
 int orthogonal=mode==(binary32?FRAME_DST_ORTHOGONAL_F32:FRAME_DST_ORTHOGONAL);
 int spectrum=(isspectrum(a)&&mode==(binary32?FRAME_SPECTRUM_F32:FRAME_SPECTRUM))||(a==TS_DST&&orthogonal);
 int paa=a==TS_PAA&&!binary32&&mode==FRAME_PADDED;
 if(report||binary32){
  if(only_haar?!haar:(!spectrum&&!paa))return TS_FORMAT;
 }else if(!spectrum&&mode!=FRAME_PADDED&&!haar)return TS_FORMAT;
 int boundary=haar?(int)(mode-haar_base):-1;
 size_t alloc=spectrum?o.block_size+2:boundary<0?2*pow2(o.block_size)+2:haar_workspace(a,count,&o,boundary,entry,NULL);
 if(!alloc)return TS_FORMAT;
 void*storage=malloc(alloc*width);double*coeff=storage;float*coeff32=storage;
 if(report){
  report->workspace_bytes=alloc*width;
  stage_add(&report->frame,stamp);
 }
 double*out=binary32||haar||spectrum||paa?NULL:calloc(alloc,8);
 void*work=boundary<0?NULL:malloc(alloc*width),*spare=boundary<0?NULL:malloc(alloc*width);
 size_t at=40;int rc=TS_MEMORY;
 if(!storage||(!binary32&&!haar&&!spectrum&&!paa&&!out)||(boundary>=0&&(!work||!spare)))goto done;
 rc=TS_FORMAT;
 for(size_t start=0;start<count;start+=o.block_size){
  stamp=stage_start(report);
  if(bytes-at<16)goto done;size_t m=get32(b+at),p=get32(b+at+4),total=get32(b+at+8),k=get32(b+at+12);at+=16;size_t expected=count-start<o.block_size?count-start:o.block_size;
  if(m!=expected||!total||total>alloc||k>total||entry*k>bytes-at)goto done;
  ts_haar_layout shape;
  if(boundary>=0){
   if(p!=m||ts_haar_shape(m,o.level,a==7,boundary,&shape)||total!=shape.count)goto done;
  }else if(p!=(a==TS_PAA||spectrum?m:pow2(m))||total!=(a==2?(size_t)fmax(1.,ceil(m*o.keep_fraction)):a==3?2*(p/2+1):p))goto done;
  memset(storage,0,alloc*width);uint32_t previous=0;
  for(size_t j=0;j<k;j++){
   uint32_t index=get32(b+at);
   if(index>=total||(j&&index<=previous))goto done;
   if(binary32){uint32_t bits=get32(b+at+4);memcpy(coeff32+index,&bits,4);if(!isfinite(coeff32[index]))goto done;}
   else{double v=getf(b+at+4);if(!isfinite(v)||(!spectrum&&!haar&&a!=TS_PAA&&fabs(v)>1e40))goto done;coeff[index]=v;}
   at+=entry;previous=index;
  }
  if(report){
   stage_add(&report->frame,stamp);
   report->coefficient_bytes+=total*width;
   report->retained_bytes+=k*width;
  }
  stamp=stage_start(report);
  if(binary32){
   if(haar)ts_haar_inverse_f32(a==7,&shape,coeff32,xf+start,work,spare);
   else {
    int err=ts_spectrum_transform_f32(a,1,coeff32,m,o.norm,orthogonal,xf+start);
    if(err){rc=err;goto done;}
   }
   for(size_t i=0;i<m;i++)if(!isfinite(xf[start+i]))goto done;
   if(report)stage_add(&report->codec,stamp);
   continue;
  }
  double *block_output=haar||spectrum||paa?x+start:out;
  if(boundary>=0)ts_haar_inverse(a==7,&shape,coeff,block_output,work,spare);
  else if(spectrum){
   int err=ts_spectrum_transform(a,1,coeff,m,o.norm,orthogonal,block_output);
   if(err){rc=err;goto done;}
  }
  else if(a==TS_PAA)paa_inverse(coeff,total,m,block_output);
  else{size_t got;int transform=(a==8||a==9)?5:a;int err=ts_transform_config_impl(cpp,transform,1,coeff,total,p,o.norm,o.level,out,alloc,&got);if(err){rc=err;goto done;}}
  for(size_t i=0;i<m;i++)if(!isfinite(block_output[i]))goto done;
  if(report)stage_add(&report->codec,stamp);
  if(out)memcpy(x+start,out,m*width);
 }
 stamp=stage_start(report);
 if(at!=bytes)goto done;*n=count;rc=TS_OK;
 if(report)stage_add(&report->frame,stamp);
 done:free(storage);free(out);free(work);free(spare);return rc;
}
int ts_c_encode_ex(int a,const double*x,size_t n,const ts_options*o,uint8_t*b,size_t cap,size_t*w){return encode_ex(0,a,x,n,o,b,cap,w,FRAME_PADDED,NULL);}
int ts_c_encode_haar(int a,const double*x,size_t n,const ts_options*o,int boundary,uint8_t*b,size_t cap,size_t*w){
 if(!ishaar(a)||boundary<0||boundary>TS_HAAR_ANTIREFLECT){if(w)*w=0;return TS_INVALID;}
 return encode_ex(0,a,x,n,o,b,cap,w,FRAME_HAAR+boundary,NULL);
}
int ts_c_encode_haar_f32(int a,const float*x,size_t n,const ts_options*o,int boundary,uint8_t*b,size_t cap,size_t*w){
 if(!ishaar(a)||boundary<0||boundary>TS_HAAR_ANTIREFLECT){if(w)*w=0;return TS_INVALID;}
 return encode_ex(0,a,x,n,o,b,cap,w,FRAME_HAAR_F32+boundary,NULL);
}
int ts_c_decode_haar_f32(const uint8_t*b,size_t bytes,float*x,size_t cap,size_t max,size_t*n){return decode_ex(0,b,bytes,x,cap,max,n,1,1,NULL);}
int ts_c_encode_spectrum(int a,const double*x,size_t n,const ts_options*o,int orthogonalize,uint8_t*b,size_t cap,size_t*w){
 if(!isspectrum(a)||orthogonalize<0||orthogonalize>1||(orthogonalize&&a!=TS_DST)){if(w)*w=0;return TS_INVALID;}
 return encode_ex(0,a,x,n,o,b,cap,w,orthogonalize?FRAME_DST_ORTHOGONAL:FRAME_SPECTRUM,NULL);
}
int ts_c_encode_spectrum_f32(int a,const float*x,size_t n,const ts_options*o,int orthogonalize,uint8_t*b,size_t cap,size_t*w){
 if(!isspectrum(a)||orthogonalize<0||orthogonalize>1||(orthogonalize&&a!=TS_DST)){if(w)*w=0;return TS_INVALID;}
 return encode_ex(0,a,x,n,o,b,cap,w,orthogonalize?FRAME_DST_ORTHOGONAL_F32:FRAME_SPECTRUM_F32,NULL);
}
int ts_c_decode_spectrum_f32(const uint8_t*b,size_t bytes,float*x,size_t cap,size_t max,size_t*n){return decode_ex(0,b,bytes,x,cap,max,n,1,0,NULL);}
int ts_c_decode_ex(const uint8_t*b,size_t bytes,double*x,size_t cap,size_t max,size_t*n){return decode_ex(0,b,bytes,x,cap,max,n,0,0,NULL);}
int ts_c_encode_blocks(int a,const void*x,size_t n,const ts_options*o,int binary32,int boundary,
                       int orthogonalize,uint8_t*b,size_t cap,size_t*w,ts_stage_report*report){
 int mode;
 if(ishaar(a)&&boundary>=0&&boundary<=TS_HAAR_ANTIREFLECT){
  mode=(binary32?FRAME_HAAR_F32:FRAME_HAAR)+boundary;
 }else if(isspectrum(a)&&boundary==-1&&(orthogonalize==0||(orthogonalize==1&&a==TS_DST))){
  mode=binary32?(orthogonalize?FRAME_DST_ORTHOGONAL_F32:FRAME_SPECTRUM_F32)
               :(orthogonalize?FRAME_DST_ORTHOGONAL:FRAME_SPECTRUM);
 }else if((a==TS_PAA||a==TS_PMC||a==TS_SWING)&&!binary32&&boundary==-1&&!orthogonalize){
  mode=FRAME_PADDED;
 }else return TS_INVALID;
 *report=(ts_stage_report){0};
 return encode_ex(0,a,x,n,o,b,cap,w,mode,report);
}
int ts_c_decode_blocks(const uint8_t*b,size_t bytes,void*x,size_t cap,size_t max,size_t*n,
                       int binary32,int haar,ts_stage_report*report){
 *report=(ts_stage_report){0};
 return decode_ex(0,b,bytes,x,cap,max,n,binary32,haar,report);
}
#ifndef TS_C_ONLY
int ts_cpp_encode_ex(int a,const double*x,size_t n,const ts_options*o,uint8_t*b,size_t cap,size_t*w){return encode_ex(1,a,x,n,o,b,cap,w,FRAME_PADDED,NULL);}
int ts_cpp_decode_ex(const uint8_t*b,size_t bytes,double*x,size_t cap,size_t max,size_t*n){return decode_ex(1,b,bytes,x,cap,max,n,0,0,NULL);}
#endif
