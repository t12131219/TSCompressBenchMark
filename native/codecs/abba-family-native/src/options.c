#include "internal.h"
void af_options_init(af_options *o, int alg) {
  if (!o) return;
  memset(o,0,sizeof(*o));o->size=sizeof(*o);o->version=1;
  o->tol=alg==2?.2:.01;o->dtol=.1;o->alpha=alg==2?.5:.1;o->scl=alg==0?0:1;
  o->min_k=1;o->max_k=100;o->norm=2;o->length_bits=8;o->increment_bits=16;
}
int af_valid_options(int alg, const af_options *o) {
  if (!o || o->size!=sizeof(*o) || o->version!=1 || alg<0 || alg>2 ||
      !isfinite(o->tol) || o->tol < 0 || !isfinite(o->alpha) || o->alpha < 0 || isnan(o->scl) || o->scl<0 || !o->min_k || o->max_k<o->min_k ||
      o->max_k>AF_MAX || o->max_len>AF_MAX || (o->norm!=1 && o->norm!=2) ||
      o->sorting>4 || !o->length_bits || o->length_bits>64 ||
      !o->increment_bits || o->increment_bits>64 ||
      (alg!=0 && (o->norm!=2 || isinf(o->scl))) || (alg==2 && o->sorting>1)) return 0;
  return 1;
}
size_t af_model_bound(size_t n,size_t k) {return n && n<=AF_MAX && k<=AF_MAX ? 128+18*(n+k) : 0;}
int af_model_encode(size_t n,int alg,double mean,double sd,double start,
                    const double *centers,size_t k,const uint32_t *labels,
                    size_t m,unsigned lb,unsigned ib,uint8_t *out,size_t cap,size_t *used) {
  if (!n || n>AF_MAX || alg<0 || alg>2 || m>=n || k>AF_MAX || (m&&!k) ||
      (!m&&n!=1) || !out || !used || (k&&!centers) || (m&&!labels) ||
      !isfinite(mean) || !isfinite(sd) || sd<=0 || (alg==2 ? isinf(start) : !isfinite(start)) ||
      !lb || lb>64 || !ib || ib>64) return -1;
  Piece *c=calloc(k?k:1,sizeof(*c));if(!c)return -2;
  for(size_t j=0;j<k;j++) {
    c[j].length=centers[2*j];c[j].inc=centers[2*j+1];
    if(!isfinite(c[j].length)||!isfinite(c[j].inc)||c[j].length<.5||c[j].length>AF_MAX){free(c);return -1;}
  }
  for(size_t j=0;j<m;j++)if(labels[j]>=k){free(c);return -1;}
  Model model={(uint32_t)n,(uint32_t)m,(uint32_t)k,alg,mean,sd,start,c,(uint32_t*)labels,lb,ib};
  int rc=af_write(&model,out,cap,used);
#ifdef TSCB_INSTRUMENT
  if (!rc) af_publish_instrument(n, m, k);
#endif
  free(c);return rc;
}

int af_qabba_codebook_fit(const double*x,size_t n,const af_train_options*t,af_qabba_codebook**book){
 size_t pieces;
 unsigned workers;
 return af_qabba_codebook_fit_series(x,&n,1,t,1,book,&pieces,&workers);
}
