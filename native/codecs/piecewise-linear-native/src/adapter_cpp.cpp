// Upstream C++ core integration / native port adapter. Apache-2.0.
extern "C" {
#include "internal.h"
}
#include "ported_multidegree.h"
#include <new>
extern "C" int pl_cpp_fit_ex(const double*axis,const double*y,size_t n,const pl_config*c,size_t limit,pl_model*m,size_t cap,size_t*count){
 if(!count)return PL_ARGUMENT;
 *count=0;int e=pl_check_ex(axis,y,n,c,limit);if(e)return e;
 if(cap<n||(!m&&n))return PL_ARGUMENT;
 if(!n)return PL_OK;
 try {
  pl_reset_cache((int)n);
  dparray data(n,vectorf(2));
  for(size_t i=0;i<n;i++){data[i][0]=axis?axis[i]:(double)(i+1)/(double)n;data[i][1]=y[i];}
  pair<list<interval>,flt> answer;
  switch(c->mode){
  case 0:{auto r=dynamicprogramming(data,c->budget,c->degree_min,c->degree_max,false);answer=getSegmentsFromDynProg(r);break;}
  case 1:answer=solveTopDownSegmentation(data,c->budget,c->degree_min,c->degree_max,false);break;
  case 2:answer=solveTopDownSegmentationFlat(data,c->budget,false);break;
  case 3:answer=solveTopDownSegmentationLinear(data,c->budget,false);break;
  case 4:answer=solveTopDownSegmentationHeuristic1(data,c->budget,false);break;
  case 5:answer=solveTopDownSegmentationHeuristic2(data,c->budget,false);break;
  }
  int hi=c->degree_max;if(c->mode==2)hi=1;if(c->mode>=3)hi=2;
  auto buffer=computeBuffer(data,hi);
  size_t s=0;
  for(const auto&t:answer.first){
   if(t.start<0||t.end<t.start||t.end>(int)n||t.degree<0||t.degree>2||s>=cap)return PL_NUMERIC;
   auto co=t.start==t.end?vectorf():bestfit(buffer,t.start,t.end,t.degree);
   m[s]=pl_model{(uint32_t)t.start,(uint32_t)t.end,(uint32_t)t.degree,{0,0,0}};
   for(size_t j=0;j<co.size();j++){if(!isfinite(co[j]))return PL_NUMERIC;m[s].coefficient[j]=co[j];}s++;
  }
  *count=s;return PL_OK;
 }catch(const std::bad_alloc&){return PL_ALLOC;}catch(...){return PL_NUMERIC;}
}
extern "C" int pl_cpp_encode(const double*y,size_t n,const pl_config*c,pl_blob*b){
 if(!b)return PL_ARGUMENT;
 b->data=nullptr;b->bytes=0;pl_model m[256];size_t s=0;
 int e=pl_cpp_fit(y,n,c,m,256,&s);return e?e:pl_store(m,s,n,b);
}

extern "C" int pl_cpp_fit(const double*y,size_t n,const pl_config*c,pl_model*m,size_t cap,size_t*count){
 if(!count)return PL_ARGUMENT;*count=0;int e=pl_check(y,n,c);return e?e:pl_cpp_fit_ex(nullptr,y,n,c,SIZE_MAX,m,cap,count);
}
extern "C" int pl_cpp_encode_ex(const double*x,const double*y,size_t n,const pl_config*c,size_t limit,pl_blob*b){
 if(!b)return PL_ARGUMENT;b->data=nullptr;b->bytes=0;
 int e=pl_check_ex(x,y,n,c,limit);if(e)return e;
 if(!n)return pl_store_ex(nullptr,0,0,x,b);
 try{size_t cap=std::max(n,(size_t)c->budget+1);std::vector<pl_model>m(cap);size_t count=0;
 e=pl_cpp_fit_ex(x,y,n,c,limit,m.data(),cap,&count);return e?e:pl_store_ex(m.data(),count,n,x,b);
 }catch(const std::bad_alloc&){return PL_ALLOC;}catch(...){return PL_NUMERIC;}
}
