/* MIT. Independent C11 numerical kernels; semantics: docs/CONTRACT.md. */
#include "internal.h"
#include <math.h>
#include <float.h>
#include <string.h>
#include <stdlib.h>
#define PI 3.141592653589793238462643383279502884
static void fft(double*r,double*i,size_t n,int inv){
 size_t a,b=0;
 for(a=1;a<n;a++){size_t bit=n>>1;while(b&bit){b^=bit;bit>>=1;}b^=bit;if(a<b){double t=r[a];r[a]=r[b];r[b]=t;t=i[a];i[a]=i[b];i[b]=t;}}
 for(size_t len=2;len<=n;len*=2){double angle=(inv?2:-2)*PI/(double)len,wr=cos(angle),wi=sin(angle);
  for(size_t start=0;start<n;start+=len){double ur=1,ui=0;for(size_t j=0;j<len/2;j++){
   size_t l=start+j,h=l+len/2;double vr=r[h]*ur-i[h]*ui,vi=r[h]*ui+i[h]*ur;
   r[h]=r[l]-vr;i[h]=i[l]-vi;r[l]+=vr;i[l]+=vi;double t=ur*wr-ui*wi;ui=ur*wi+ui*wr;ur=t;
  }}
 }if(inv)for(a=0;a<n;a++){r[a]/=(double)n;i[a]/=(double)n;}
}
void ts_c_transform(int alg,const double*x,size_t n,double*y,int inverse){
 double r[512]={0},im[512]={0};
 if(alg==TS_DST){
  double v[256]={0};if(!inverse){for(size_t j=0;j<n;j++)v[j]=(j&1)?-x[j]:x[j];ts_c_transform(TS_DCT,v,n,y,0);for(size_t j=0;j<n/2;j++){double t=y[j];y[j]=y[n-1-j];y[n-1-j]=t;}for(size_t j=0;j<n;j++)y[j]*=sqrt((j==n-1?4.:2.)*n);}
  else{for(size_t j=0;j<n;j++)v[j]=x[n-1-j]/sqrt((j==0?4.:2.)*n);ts_c_transform(TS_DCT,v,n,y,1);for(size_t j=1;j<n;j+=2)y[j]=-y[j];}return;
 }
 if(alg==TS_HARTLEY){memcpy(r,x,n*8);fft(r,im,n,0);for(size_t j=0;j<n;j++)y[j]=(r[j]-im[j])/(inverse?(double)n:1.);return;}
 if(alg==TS_WP){size_t level=0;for(size_t len=n;len>1&&level<3;len/=2)level++;size_t nodes=(size_t)1<<level,width=n/nodes;double h=sqrt(.5);
  if(!inverse){memcpy(r,x,n*8);for(size_t len=n;len>width;len/=2){for(size_t base=0;base<n;base+=len)for(size_t j=0;j<len/2;j++){im[base+j]=r[base+2*j]*h+r[base+2*j+1]*h;im[base+len/2+j]=r[base+2*j]*h-r[base+2*j+1]*h;}memcpy(r,im,n*8);}for(size_t k=0;k<nodes;k++)memcpy(y+k*width,r+(k^(k>>1))*width,width*8);}
  else{for(size_t k=0;k<nodes;k++)memcpy(r+(k^(k>>1))*width,x+k*width,width*8);for(size_t len=width*2;len<=n;len*=2){for(size_t base=0;base<n;base+=len)for(size_t j=0;j<len/2;j++){im[base+2*j]=r[base+j]*h+r[base+len/2+j]*h;im[base+2*j+1]=r[base+j]*h-r[base+len/2+j]*h;}memcpy(r,im,n*8);}memcpy(y,r,n*8);}return;
 }

 if(alg==TS_PAA){size_t s=(n+7)/8,k=0;double sum=0,step=(double)n/s;
  if(!inverse){if(n%s==0){size_t w=n/s;for(size_t j=0;j<s;j++){sum=0;for(size_t t=j*w;t<(j+1)*w;t++)sum+=x[t];y[j]=sum/w;}}
   else {for(size_t j=0;j<s-1;j++){double end=(j+1)*step-1;for(;k<end;k++)sum+=x[k];double delta=end-(size_t)end;sum+=delta*x[k];y[j]=sum/step;sum=(1-delta)*x[k++];}for(;k<n;k++)sum+=x[k];y[s-1]=sum/step;}}
  else {for(size_t t=0;t<n;t++){double v=0;size_t a=(size_t)(t/step),b=(size_t)((t+1)/step);if(b>=s)b=s-1;for(size_t j=a;j<=b;j++){double lo=fmax((double)t,j*step),hi=fmin((double)t+1,(j+1)*step);if(hi>lo)v+=(hi-lo)*x[j];}y[t]=v;}}return;
 }
 if(alg==TS_DFT){if(!inverse){memcpy(r,x,n*8);fft(r,im,n,0);for(size_t j=0;j<=n/2;j++){y[2*j]=r[j];y[2*j+1]=im[j];}}
  else{for(size_t j=0;j<=n/2;j++){r[j]=x[2*j];im[j]=x[2*j+1];}for(size_t j=1;j<(n+1)/2;j++){r[n-j]=r[j];im[n-j]=-im[j];}fft(r,im,n,1);memcpy(y,r,n*8);}return;}
 if(alg==TS_DCT){if(!inverse){for(size_t j=0;j<n;j++){r[j]=x[j];r[2*n-1-j]=x[j];}fft(r,im,2*n,0);for(size_t j=0;j<n;j++){double a=PI*j/(2*n);y[j]=(r[j]*cos(a)+im[j]*sin(a))/sqrt(2.*n);if(j==0)y[j]/=sqrt(2.);}}
  else{for(size_t j=0;j<n;j++){double v=x[j]*sqrt(2.*n)*(j==0?sqrt(2.):1),a=PI*j/(2*n);r[j]=v*cos(a);im[j]=v*sin(a);if(j){r[2*n-j]=r[j];im[2*n-j]=-im[j];}}fft(r,im,2*n,1);memcpy(y,r,n*8);}return;}
 memcpy(r,x,n*8);double h=sqrt(.5);
 if(!inverse){for(size_t len=n;len>1;len/=2){for(size_t j=0;j<len/2;j++){im[j]=(r[2*j]*h+r[2*j+1]*h);im[len/2+j]=(r[2*j]*h-r[2*j+1]*h);}memcpy(r,im,len*8);}}
 else{for(size_t len=2;len<=n;len*=2){for(size_t j=0;j<len/2;j++){im[2*j]=r[j]*h+r[len/2+j]*h;im[2*j+1]=r[j]*h-r[len/2+j]*h;}memcpy(r,im,len*8);}}
 memcpy(y,r,n*8);
}
static void line(size_t s,float v,size_t e,double end,double*a,double*b){*a=(end-v)/(double)(e-s);*b=v-*a*(double)s;}
int ts_c_models(int alg,const double*x,size_t n,double eps,ts_model*out,size_t*count){
 size_t c=0;if(!n){*count=0;return 0;}float e=(float)eps;
 if(alg==TS_PMC){float hi=FLT_TRUE_MIN,lo=FLT_MAX,value=0;size_t begin=0;
  for(size_t j=0;j<n;j++){float v=(float)x[j];if(v>hi)hi=v;if(v<lo)lo=v;
   if(hi-lo<=e && j>begin){value=hi-(hi-lo)/2.f;}
   else{if(j>begin)out[c++]=(ts_model){j-begin,value,0};begin=j;hi=lo=value=v;}}
  out[c++]=(ts_model){n-begin,value,0};
 }else{
  if(n<2)return TS_INVALID;
  size_t start=0,current=1;float first=(float)x[0];double ua,ub,la,lb;
  line(start,first,1,(float)((float)x[1]+e),&ua,&ub);line(start,first,1,(float)((float)x[1]-e),&la,&lb);
  for(;;){if(current==n-1){double a,b;line(start,first,current,((ua*current+ub)+(la*current+lb))/2,&a,&b);out[c++]=(ts_model){current-start+1,a,b};break;}
   size_t prev=current++;float v=(float)x[current];
   if(ua*current+ub<(float)(v-e)||la*current+lb>(float)(v+e)){
    double a,b;line(start,first,prev,((ua*prev+ub)+(la*prev+lb))/2,&a,&b);out[c++]=(ts_model){prev-start,a,b};first=(float)(a*prev+b);start=prev;
    line(start,first,current,(float)(v+e),&ua,&ub);line(start,first,current,(float)(v-e),&la,&lb);
   }else{double a,b;line(start,first,current,(float)(v+e),&a,&b);if(ua*current+ub>a*current+b){ua=a;ub=b;}line(start,first,current,(float)(v-e),&a,&b);if(la*current+lb<a*current+b){la=a;lb=b;}}
  }
 }*count=c;return 0;
}
int ts_c_threshold(const double*x,size_t n,double tau,int soft,double*y){
 if(n>10000000||(!x&&n)||(!y&&n)||!isfinite(tau)||tau<0||(soft!=0&&soft!=1)||(soft&&tau==0))return TS_INVALID;
 for(size_t j=0;j<n;j++)if(!isfinite(x[j])||fabs(x[j])>1e40)return TS_INVALID;
 for(size_t j=0;j<n;j++){double v=x[j],m=fabs(v);y[j]=soft?(m==0?copysign(0.,v):v*fmax(0.,1.-tau/m)):(m<tau?0.:v);}return TS_OK;
}
static const ts_kernels c_kernels={ts_c_models,ts_c_transform,ts_c_threshold};
int ts_c_transform_full(int a,int inv,const double*x,size_t in,size_t n,double*y,size_t cap,size_t*w){return ts_transform_full(&c_kernels,a,inv,x,in,n,y,cap,w);}

int ts_c_encode(int a,const double*x,size_t n,double e,uint8_t*b,size_t cap,size_t*w){return ts_encode(&c_kernels,a,x,n,e,b,cap,w);}
int ts_c_decode(const uint8_t*b,size_t len,double*x,size_t cap,size_t max,size_t*n){return ts_decode(&c_kernels,b,len,x,cap,max,n);}

int ts_c_encode_fixed(int a,const double*x,size_t n,double e,uint8_t*b,size_t cap,size_t*w,ts_stage_report*report){
 return ts_encode_fixed(&c_kernels,a,x,n,e,b,cap,w,report);
}
int ts_c_decode_fixed(const uint8_t*b,size_t len,double*x,size_t cap,size_t max,size_t*n,ts_stage_report*report){
 return ts_decode_fixed(&c_kernels,b,len,x,cap,max,n,report);
}

static void transform_extended(int alg,const double*x,size_t n,double*y,int inverse,int depth,double*r,double*im,double*v){
 memset(r,0,2*n*sizeof(double));memset(im,0,2*n*sizeof(double));
 if(alg==TS_DST){
 if(!inverse){for(size_t j=0;j<n;j++)v[j]=(j&1)?-x[j]:x[j];transform_extended(TS_DCT,v,n,y,0,depth,r,im,v);for(size_t j=0;j<n/2;j++){double t=y[j];y[j]=y[n-1-j];y[n-1-j]=t;}for(size_t j=0;j<n;j++)y[j]*=sqrt((j==n-1?4.:2.)*n);}
  else{for(size_t j=0;j<n;j++)v[j]=x[n-1-j]/sqrt((j==0?4.:2.)*n);transform_extended(TS_DCT,v,n,y,1,depth,r,im,v);for(size_t j=1;j<n;j+=2)y[j]=-y[j];}return;
 }
 if(alg==TS_HARTLEY){memcpy(r,x,n*8);fft(r,im,n,0);for(size_t j=0;j<n;j++)y[j]=(r[j]-im[j])/(inverse?(double)n:1.);return;}
 if(alg==TS_WP){size_t level=0;for(size_t len=n;len>1&&level<(size_t)depth;len/=2)level++;size_t nodes=(size_t)1<<level,width=n/nodes;double h=sqrt(.5);
  if(!inverse){memcpy(r,x,n*8);for(size_t len=n;len>width;len/=2){for(size_t base=0;base<n;base+=len)for(size_t j=0;j<len/2;j++){im[base+j]=r[base+2*j]*h+r[base+2*j+1]*h;im[base+len/2+j]=r[base+2*j]*h-r[base+2*j+1]*h;}memcpy(r,im,n*8);}for(size_t k=0;k<nodes;k++)memcpy(y+k*width,r+(k^(k>>1))*width,width*8);}
  else{for(size_t k=0;k<nodes;k++)memcpy(r+(k^(k>>1))*width,x+k*width,width*8);for(size_t len=width*2;len<=n;len*=2){for(size_t base=0;base<n;base+=len)for(size_t j=0;j<len/2;j++){im[base+2*j]=r[base+j]*h+r[base+len/2+j]*h;im[base+2*j+1]=r[base+j]*h-r[base+len/2+j]*h;}memcpy(r,im,n*8);}memcpy(y,r,n*8);}return;
 }

 if(alg==TS_PAA){size_t s=(n+7)/8,k=0;double sum=0,step=(double)n/s;
  if(!inverse){if(n%s==0){size_t w=n/s;for(size_t j=0;j<s;j++){sum=0;for(size_t t=j*w;t<(j+1)*w;t++)sum+=x[t];y[j]=sum/w;}}
   else {for(size_t j=0;j<s-1;j++){double end=(j+1)*step-1;for(;k<end;k++)sum+=x[k];double delta=end-(size_t)end;sum+=delta*x[k];y[j]=sum/step;sum=(1-delta)*x[k++];}for(;k<n;k++)sum+=x[k];y[s-1]=sum/step;}}
  else {for(size_t t=0;t<n;t++){double v=0;size_t a=(size_t)(t/step),b=(size_t)((t+1)/step);if(b>=s)b=s-1;for(size_t j=a;j<=b;j++){double lo=fmax((double)t,j*step),hi=fmin((double)t+1,(j+1)*step);if(hi>lo)v+=(hi-lo)*x[j];}y[t]=v;}}return;
 }
 if(alg==TS_DFT){if(!inverse){memcpy(r,x,n*8);fft(r,im,n,0);for(size_t j=0;j<=n/2;j++){y[2*j]=r[j];y[2*j+1]=im[j];}}
  else{for(size_t j=0;j<=n/2;j++){r[j]=x[2*j];im[j]=x[2*j+1];}for(size_t j=1;j<(n+1)/2;j++){r[n-j]=r[j];im[n-j]=-im[j];}fft(r,im,n,1);memcpy(y,r,n*8);}return;}
 if(alg==TS_DCT){if(!inverse){for(size_t j=0;j<n;j++){r[j]=x[j];r[2*n-1-j]=x[j];}fft(r,im,2*n,0);for(size_t j=0;j<n;j++){double a=PI*j/(2*n);y[j]=(r[j]*cos(a)+im[j]*sin(a))/sqrt(2.*n);if(j==0)y[j]/=sqrt(2.);}}
  else{for(size_t j=0;j<n;j++){double v=x[j]*sqrt(2.*n)*(j==0?sqrt(2.):1),a=PI*j/(2*n);r[j]=v*cos(a);im[j]=v*sin(a);if(j){r[2*n-j]=r[j];im[2*n-j]=-im[j];}}fft(r,im,2*n,1);memcpy(y,r,n*8);}return;}
 memcpy(r,x,n*8);double h=sqrt(.5);
 if(!inverse){for(size_t len=n;len>(n>>(size_t)depth);len/=2){for(size_t j=0;j<len/2;j++){im[j]=(r[2*j]*h+r[2*j+1]*h);im[len/2+j]=(r[2*j]*h-r[2*j+1]*h);}memcpy(r,im,len*8);}}
 else{for(size_t len=(n>>(size_t)depth)*2;len<=n;len*=2){for(size_t j=0;j<len/2;j++){im[2*j]=r[j]*h+r[len/2+j]*h;im[2*j+1]=r[j]*h-r[len/2+j]*h;}memcpy(r,im,len*8);}}
 memcpy(y,r,n*8);
}

int ts_c_transform_config(int a,int inverse,const double*x,size_t in,size_t n,int norm,int level,double*y,size_t cap,size_t*w){
 return ts_transform_config_impl(0,a,inverse,x,in,n,norm,level,y,cap,w);
}
int ts_c_extended_kernel(int a,const double*x,size_t n,double*y,int inv,int depth){
 double*scratch=(double*)calloc(5*n,sizeof(double));if(!scratch)return TS_MEMORY;
 transform_extended(a,x,n,y,inv,depth,scratch,scratch+2*n,scratch+4*n);free(scratch);return TS_OK;
}
