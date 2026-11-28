/* Fixed QABBA codebook inference. Existing ABF writer/decoder remain authoritative. */
#include "internal.h"
struct af_qabba_codebook {
  af_options options;
  size_t k;
  double *raw, *centers;
};
static uint32_t rd32(const uint8_t *p) { uint32_t u=0; for(unsigned j=0;j<4;j++)u|=(uint32_t)p[j]<<(8*j);return u; }
static void wr32(uint8_t *p,uint32_t u) {for(unsigned j=0;j<4;j++)p[j]=(uint8_t)(u>>(8*j));}
static double rdf(const uint8_t *p) {uint64_t u=0;double d;for(unsigned j=0;j<8;j++)u|=(uint64_t)p[j]<<(8*j);memcpy(&d,&u,8);return d;}
static void wrf(uint8_t *p,double d) {uint64_t u;memcpy(&u,&d,8);for(unsigned j=0;j<8;j++)p[j]=(uint8_t)(u>>(8*j));}
static double rdi(const uint8_t *p,unsigned n) {
  uint64_t u=0;for(unsigned j=0;j<n;j++)u|=(uint64_t)p[j]<<(8*j);
  if(u&((uint64_t)1<<(8*n-1)))return -(double)((~u)&(n==8?UINT64_MAX:(((uint64_t)1<<(8*n))-1)))-1;
  return (double)u;
}
void af_qabba_codebook_free(af_qabba_codebook *b) {if(b){free(b->raw);free(b->centers);free(b);}}
int af_qabba_codebook_create(const double *centers,size_t k,const af_options *o,af_qabba_codebook **result) {
  if(!result)return -1;
  *result=NULL;
  if(!centers||!o||o->size!=sizeof(*o)||o->version!=1||!k||k>AF_MAX||
     !isfinite(o->tol)||o->tol<0||o->max_len>AF_MAX||o->norm!=2||
     !o->length_bits||o->length_bits>64||!o->increment_bits||o->increment_bits>64)return -1;
  af_qabba_codebook *b=calloc(1,sizeof(*b));if(!b)return -2;
  b->options=*o;b->k=k;b->raw=malloc(2*k*sizeof(double));b->centers=malloc(2*k*sizeof(double));
  size_t cap=af_model_bound(2,k),used=0;uint8_t *p=malloc(cap);uint32_t label=0;
  if(!b->raw||!b->centers||!p){free(p);af_qabba_codebook_free(b);return -2;}
  memcpy(b->raw,centers,2*k*sizeof(double));
  int e=af_model_encode(2,2,0,1,0,centers,k,&label,1,o->length_bits,o->increment_bits,p,cap,&used);
  if(e){free(p);af_qabba_codebook_free(b);return e;}
  /* Use exactly the writer's quantized centers, as the upstream reuse adapter does. */
  double sl=rdf(p+44),zl=rdf(p+52),si=rdf(p+60),zi=rdf(p+68);
  unsigned ls=o->length_bits<=8?1:o->length_bits<=16?2:o->length_bits<=32?4:8;
  unsigned is=o->increment_bits<=8?1:o->increment_bits<=16?2:o->increment_bits<=32?4:8;
  size_t at=76;
  for(size_t j=0;j<k;j++) {
    b->centers[2*j]=rdi(p+at,ls)*sl+zl;at+=ls;
    b->centers[2*j+1]=rdi(p+at,is)*si+zi;at+=is;
    if(!isfinite(b->centers[2*j])||b->centers[2*j]<.5||b->centers[2*j]>AF_MAX||!isfinite(b->centers[2*j+1])) {
      free(p);af_qabba_codebook_free(b);return -1;
    }
  }
  free(p);*result=b;return 0;
}
int af_qabba_codebook_info(const af_qabba_codebook *b,af_options *o,size_t *k) {
  if(!b||!o||!k)return -1;
  *o=b->options;*k=b->k;return 0;
}
size_t af_qabba_codebook_size(const af_qabba_codebook *b) {return b?32+16*b->k:0;}
int af_qabba_codebook_save(const af_qabba_codebook *b,uint8_t *p,size_t cap,size_t *used) {
  if(!used)return -1;
  *used=0;if(!b||!p)return -1;
  size_t n=af_qabba_codebook_size(b);if(cap<n)return -2;
  memset(p,0,32);memcpy(p,"QCB2",4);wr32(p+4,(uint32_t)b->k);wr32(p+8,b->options.max_len);
  wr32(p+12,b->options.length_bits);wr32(p+16,b->options.increment_bits);wrf(p+24,b->options.tol);
  for(size_t j=0;j<2*b->k;j++)wrf(p+32+8*j,b->raw[j]);
  *used=n;return 0;
}
int af_qabba_codebook_load(const uint8_t *p,size_t n,af_qabba_codebook **b) {
  if(!b)return -1;
  *b=NULL;
  if(!p||n<32||memcmp(p,"QCB2",4)||rd32(p+20))return -1;
  size_t k=rd32(p+4);if(!k||k>AF_MAX||n!=32+16*k)return -1;
  af_options o;af_options_init(&o,2);o.max_len=rd32(p+8);o.length_bits=rd32(p+12);o.increment_bits=rd32(p+16);o.tol=rdf(p+24);
  double *raw=malloc(16*k);if(!raw)return -2;
  for(size_t j=0;j<2*k;j++)raw[j]=rdf(p+32+8*j);
  int e=af_qabba_codebook_create(raw,k,&o,b);free(raw);return e;
}
int af_qabba_codebook_encode_at(const af_qabba_codebook *b, const double *x, size_t n,
                                double start, uint8_t *out, size_t cap, size_t *used) {
  if (!used) return -1;
  *used = 0;
  if (!b || !x || n < 2 || n > AF_MAX || !out || isinf(start)) return -1;
  for (size_t j = 0; j < n; j++)
    if (!isfinite(x[j]) || fabs(x[j]) > 1e150) return -1;
  Piece *pieces = malloc(n * sizeof(*pieces));
  uint32_t *labels = malloc(n * sizeof(*labels));
  if (!pieces || !labels) { free(pieces); free(labels); return -2; }
  size_t m = af_segment(x, n, b->options.tol, b->options.norm, b->options.max_len, pieces);
  for (size_t j = 0; j < m; j++) {
    double best = INFINITY;
    size_t id = 0;
    for (size_t k = 0; k < b->k; k++) {
      double a = b->centers[2*k] - pieces[j].length, d = b->centers[2*k+1] - pieces[j].inc;
      double distance = sqrt(a*a + d*d);
      if (distance < best) { best = distance; id = k; }
    }
    labels[j] = (uint32_t)id;
  }
  int status = af_model_encode(n, 2, 0, 1, start, b->raw, b->k, labels, m,
                               b->options.length_bits, b->options.increment_bits, out, cap, used);
  free(pieces);
  free(labels);
  return status;
}

int af_qabba_codebook_encode(const af_qabba_codebook *b, const double *x, size_t n,
                             uint8_t *out, size_t cap, size_t *used) {
  return af_qabba_codebook_encode_at(b, x, n, n && x ? x[0] : 0, out, cap, used);
}
