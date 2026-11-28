/* ABBA incremental and k-means digitization. */
#include "internal.h"
static int compare_double(const void*a,const void*b){double x=*(const double*)a,y=*(const double*)b;return (x>y)-(x<y);}
static int sign(double x){return (x>0)-(x<0);}
typedef struct {
 Piece center;
 size_t count, first;
 int id;
} AbbaSymbol;

static int compare_symbol(const void *a, const void *b) {
 const AbbaSymbol *x=a, *y=b;
 if(x->count!=y->count)return x->count>y->count?-1:1;
 return (x->first>y->first)-(x->first<y->first);
}

int af_abba_order_symbols(Piece *centers, uint32_t *labels, size_t m, int k, int *mapping) {
 AbbaSymbol *symbols=calloc((size_t)k,sizeof(*symbols));
 if(!symbols)return -2;
 for(int j=0;j<k;j++) {symbols[j].center=centers[j];symbols[j].id=j;}
 for(size_t j=0;j<m;j++) {
  AbbaSymbol *symbol=symbols+labels[j];
  if(!symbol->count++)symbol->first=j;
 }
 qsort(symbols,(size_t)k,sizeof(*symbols),compare_symbol);
 for(int j=0;j<k;j++) {centers[j]=symbols[j].center;mapping[symbols[j].id]=j;}
 for(size_t j=0;j<m;j++)labels[j]=(uint32_t)mapping[labels[j]];
 free(symbols);
 return k;
}

static int incremental(const Piece*p,size_t m,const af_options*o,const af_train_options*t,Piece*c,uint32_t*labels){
 int *order=malloc(m*sizeof(int)),*time=malloc(m*sizeof(int));double*vals=malloc(m*sizeof(double)),*med=malloc(m*sizeof(double)),*weights=malloc(m*sizeof(double));
 if(!order||!time||!vals||!med||!weights){free(order);free(time);free(vals);free(med);free(weights);return -2;}
 for(size_t j=0;j<m;j++){order[j]=(int)j;vals[j]=t->symmetric?fabs(p[j].inc):p[j].inc;}af_argsort(vals,order,(int)m);
 size_t start=0,end=0;int k=0,last_sign=sign(p[order[0]].inc),changed_sign=0,sorted=0;double center=p[order[0]].inc;
 while(end<m){
  double previous=center,err=INFINITY;size_t ell=end-start+2;
  if(end+1<m){
   for(size_t j=0;j<ell;j++)time[j]=order[start+j];
   for(size_t j=1;j<ell;j++){int v=time[j];size_t i=j;while(i&&time[i-1]>v){time[i]=time[i-1];i--;}time[i]=v;}
   if(sign(p[order[end+1]].inc)!=last_sign)changed_sign=1;
   for(size_t j=0;j<ell;j++)vals[j]=p[time[j]].inc;
   if(!t->weighted){
    if(o->norm==1){memcpy(med,vals,ell*sizeof(double));qsort(med,ell,sizeof(double),compare_double);center=(med[(ell-1)/2]+med[ell/2])/2;}
    else center=af_sum(vals,ell)/ell;
   }else if(o->norm==2){double weight=ell*(ell+1)/2.;for(size_t j=0;j<ell;j++){med[j]=vals[j]*weight;weight-=j+1;}center=af_sum(med,ell)/(ell*(ell+1)*(2*ell+1)/6.);}
   else{
    double cumulative=0;for(size_t j=0;j<ell;j++){cumulative+=vals[j];med[j]=cumulative/(j+1);weights[j]=j+1;}
    for(size_t j=1;j<ell;j++){double v=med[j],w=weights[j];size_t i=j;while(i&&med[i-1]>v){med[i]=med[i-1];weights[i]=weights[i-1];i--;}med[i]=v;weights[i]=w;}
    double half=ell*(ell+1)/4.,cumulative_weight=0;center=med[ell-1];for(size_t j=0;j<ell;j++){cumulative_weight+=weights[j];if(cumulative_weight>=half){center=cumulative_weight==half&&j+1<ell?(med[j]+med[j+1])/2:med[j];break;}}
   }
   err=0;double cumulative=0;for(size_t j=0;j<ell;j++){double v;if(t->weighted){cumulative+=vals[j];v=cumulative-(j+1)*center;}else v=vals[j]-center;if(o->norm==1&&!t->weighted){if(fabs(v)>err)err=fabs(v);}else err+=o->norm==1?fabs(v):v*v;}
  }
  if(end+1<m&&err<ell*o->dtol){end++;continue;}
  c[k].length=0;c[k].inc=previous;for(size_t j=start;j<=end;j++){labels[order[j]]=k;c[k].length+=p[order[j]].length;}c[k].length/=end-start+1;
  if(t->symmetric&&!sorted&&changed_sign){
   for(size_t j=end+2;j<m;j++){int v=order[j];size_t i=j;while(i>end+1&&(sign(p[order[i-1]].inc)>sign(p[v].inc)||(sign(p[order[i-1]].inc)==sign(p[v].inc)&&fabs(p[order[i-1]].inc)>fabs(p[v].inc)))){order[i]=order[i-1];i--;}order[i]=v;}sorted=1;
  }
  k++;start=end+1;end=start;if(start<m)center=p[order[start]].inc;
 }
 free(order);free(time);free(vals);free(med);free(weights);return k;
}
void af_train_options_init(af_train_options*t,int alg){if(!t)return;memset(t,0,sizeof(*t));t->size=sizeof(*t);t->version=1;af_options_init(&t->base,alg);t->max_iter=alg==2?100:300;t->restarts=alg==2?1:10;t->symbols=2;t->seed=alg==2?42:0;t->sample_rate=.5;}
int af_training_valid(const af_train_options*t,int alg){return t&&t->size==sizeof(*t)&&t->version==1&&t->method<=3&&t->max_iter&&t->max_iter<=10000&&t->restarts&&t->restarts<=100&&t->symbols&&t->symbols<=AF_MAX&&isfinite(t->sample_rate)&&t->sample_rate>0&&t->sample_rate<=1&&t->weighted<=1&&t->symmetric<=1&&(t->method!=2||alg==0)&&(t->method!=3||alg==2)&&(alg!=1||t->method==0)&&t->seed<=UINT32_MAX&&(alg!=2||t->restarts==1);}
int af_abba_cluster_training(const Piece*p,size_t m,size_t n,const af_options*o,const af_train_options*t,Piece*c,uint32_t*lab){
 if(m<o->min_k)return -1;
 if(t->method==2)return incremental(p,m,o,t,c,lab);
 Piece*x=malloc(m*sizeof(Piece));uint32_t*labels=malloc(m*sizeof(uint32_t));if(!x||!labels){free(x);free(labels);return -2;}
 double features[AF_MAX];
 for (size_t j=0;j<m;j++) features[j]=p[j].length;
 double sl=sqrt(af_abba_variance(features,m));
 if(sl<=DBL_EPSILON)sl=1;
 for (size_t j=0;j<m;j++) features[j]=p[j].inc;
 double si=sqrt(af_abba_variance(features,m));
 if(si<=DBL_EPSILON)si=1;
 int increment_only=o->scl==0;
 int length_only=isinf(o->scl);
 double weight=(increment_only||length_only)?1:o->scl;
 if(!isfinite(weight)||weight<=0){free(x);free(labels);return -1;}
 /* Keep squared distances and restart costs representable, including explicit
  * extreme scl requests. Never let an all-infinite cost leave best uninitialized. */
 double coordinate_limit=sqrt(DBL_MAX/(16.*m));
 for(size_t j=0;j<m;j++){
  x[j].length=increment_only?0:(p[j].length/sl)*weight;
  x[j].inc=length_only?0:p[j].inc/si;
  if(!isfinite(x[j].length)||!isfinite(x[j].inc)||
     fabs(x[j].length)>coordinate_limit||fabs(x[j].inc)>coordinate_limit){
   free(x);free(labels);return -1;
  }
 }
 int mink=(int)o->min_k,maxk=(int)o->max_k;if(maxk>(int)m)maxk=(int)m;if(mink>maxk)mink=maxk;
 if(o->dtol==0)mink=maxk;
 double bound=6.*(n-m)/(n*(double)m)*(o->dtol*o->dtol/.04);int k=-1;
 for(int requested=mink;requested<=maxk;requested++){
  k=af_abba_elkan(x,m,requested,t,c,labels,increment_only||length_only);
  if(k<0)break;
   double worst=0;
  for (int h=0;h<k;h++) {
   size_t count=0;
   double increments[AF_MAX];
   for (size_t j=0;j<m;j++) if (labels[j]==(uint32_t)h) {
    features[count]=x[j].length-c[h].length;
    increments[count++]=x[j].inc-c[h].inc;
   }
   if (count>1) worst=fmax(worst,fmax(af_abba_variance(features,count),af_abba_variance(increments,count)));
  }
  if(worst<=bound)break;
 }
 if(k>0){
  for(int h=0;h<k;h++){
   if (increment_only || length_only) {
    size_t count=0;
    for (size_t j=0;j<m;j++) if (labels[j]==(uint32_t)h)
     features[count++]=increment_only?p[j].length:p[j].inc;
    double average=af_sum(features,count)/count;
    if (increment_only) {c[h].length=average;c[h].inc*=si;}
    else {c[h].inc=average;c[h].length*=sl;}
   } else {c[h].length*=sl;c[h].length/=weight;c[h].inc*=si;}
  }
  memcpy(lab,labels,m*sizeof(*lab));
 }
 free(x);free(labels);return k;
}
