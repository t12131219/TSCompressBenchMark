/* GPL-3.0-or-later. C11 algorithm port of Ryan Marcus plr, Copyright 2019.
 * Separate segmentation implementation from plr_cpp.cpp. */
#include "internal.h"
#include <stdlib.h>
#include <string.h>
#ifdef TSCB_INSTRUMENT
#include "counters.h"
static BB_INSTRUMENT_TLS struct {
    uint64_t total_values, segment_count;
} last_instrument;
BB_INSTRUMENT_GETTER("{" BB_INSTRUMENT_FIELD(total_values) "," BB_INSTRUMENT_FIELD(segment_count) "}",
    last_instrument.total_values, last_instrument.segment_count)
#endif
typedef struct { point *p; size_t begin,end,capacity; int upper; } hull;
static int hull_push(hull *h,point p) {
    if(h->end==h->capacity) {
        if(h->begin) {
            memmove(h->p,h->p+h->begin,(h->end-h->begin)*sizeof(point));
            h->end-=h->begin; h->begin=0;
        } else {
            size_t c=h->capacity?h->capacity*2:8;
            point *a=(point*)realloc(h->p,c*sizeof(point));
            if(!a) return PLR_ALLOC;
            h->p=a; h->capacity=c;
        }
    }
    h->p[h->end++]=p;
    while(h->end-h->begin>2) {
        point p1=h->p[h->end-1],p2=h->p[h->end-2],p3=h->p[h->end-3];
        line l=line_to(p1,p3);
        if((h->upper&&above(p2,l))||(!h->upper&&below(p2,l))) {
            h->p[h->end-2]=p1; h->end--;
        } else break;
    }
    return PLR_OK;
}
static plr_segment segment(point start,point intersect,line low,line high,double stop) {
    double a=plr_average(low,high);
    plr_segment s={start.x,stop,a,-a*intersect.x+intersect.y}; return s;
}
struct plr_c_stream {
#ifdef TSCB_INSTRUMENT
 size_t instrument_segments;
#endif
 int state,algorithm,finished,failed; double g,last; size_t values,max_values;
 point s0,sint;line low,high;hull upper,lower;
};
static int process_core(plr_c_stream*m,point p,plr_segment*out,int*emitted){
 double g=m->g;int err=0;
        if(m->state==0) { m->s0=p; m->state=1; return PLR_OK; }
        if(m->state==1) {
            m->low=line_to(bound(m->s0,g),bound(p,-g));
            m->high=line_to(bound(m->s0,-g),bound(p,g));
            if(m->algorithm==PLR_GREEDY) m->sint=plr_intersection(m->low,m->high);
            else {
                m->upper.begin=m->upper.end=m->lower.begin=m->lower.end=0;
                if((err=hull_push(&m->upper,bound(m->s0,g))) ||
                   (err=hull_push(&m->upper,bound(p,g))) ||
                   (err=hull_push(&m->lower,bound(m->s0,-g))) ||
                   (err=hull_push(&m->lower,bound(p,-g)))) return err;
            }
            m->state=2; return PLR_OK;
        }
        if(!(above(p,m->low)&&below(p,m->high))) {
            if(m->algorithm==PLR_OPTIMAL) m->sint=plr_intersection(m->low,m->high);
            *out=segment(m->s0,m->sint,m->low,m->high,p.x); *emitted=1;
            m->s0=p; m->state=1; return PLR_OK;
        }
        point u=bound(p,g),l=bound(p,-g);
        if(below(u,m->high)) {
            if(m->algorithm==PLR_GREEDY) m->high=line_to(m->sint,u);
            else {
                double best=INFINITY; size_t idx=m->lower.begin;
                for(size_t j=m->lower.begin;j<m->lower.end;j++) {
                    double a=plr_slope(m->lower.p[j],u);
                    if(a<best) { best=a; idx=j; }
                }
                m->high=line_to(u,m->lower.p[idx]); m->lower.begin=idx;
                if((err=hull_push(&m->lower,l))) return err;
            }
        }
        if(above(l,m->low)) {
            if(m->algorithm==PLR_GREEDY) m->low=line_to(m->sint,l);
            else {
                double best=-INFINITY; size_t idx=m->upper.begin;
                for(size_t j=m->upper.begin;j<m->upper.end;j++) {
                    double a=plr_slope(m->upper.p[j],l);
                    if(a>best) { best=a; idx=j; }
                }
                m->low=line_to(l,m->upper.p[idx]); m->upper.begin=idx;
                if((err=hull_push(&m->upper,u))) return err;
            }
        }
 return PLR_OK;
}
int plr_c_stream_create(double g,int a,size_t max_values,plr_c_stream**out){
 if(!out)return PLR_INVALID;*out=NULL;size_t z;
 int e=plr_validate(NULL,0,g,a,NULL,0,&z);if(e||max_values>PLR_MAX_VALUES)return PLR_INVALID;
 plr_c_stream*m=(plr_c_stream*)calloc(1,sizeof(*m));if(!m)return PLR_ALLOC;
 m->g=g;m->algorithm=a;m->max_values=max_values;m->upper.upper=1;*out=m;return PLR_OK;
}
int plr_c_stream_process(plr_c_stream*m,double x,double y,plr_segment*out,int*emitted){
 if(!emitted)return PLR_INVALID;*emitted=0;
 if(!m||!out||m->failed||m->finished)return PLR_INVALID;
 if(!plr_point_valid(x,y,m->g)||(m->values&&x<=m->last))return PLR_INVALID;
 if(m->values>=m->max_values)return PLR_CAPACITY;
 int e=process_core(m,(point){x,y},out,emitted);
 if(!e&&*emitted&&(!isfinite(out->slope)||!isfinite(out->intercept)))e=PLR_NUMERIC;
 if(e){m->failed=1;*emitted=0;return e;}
#ifdef TSCB_INSTRUMENT
 m->instrument_segments += *emitted;
#endif
 m->values++;m->last=x;return PLR_OK;
}
int plr_c_stream_finish(plr_c_stream*m,plr_segment*out,int*emitted){
 if(!emitted)return PLR_INVALID;*emitted=0;
 if(!m||!out||m->failed||m->finished)return PLR_INVALID;
 if(m->state==1){*out=(plr_segment){m->s0.x,DBL_MAX,0,m->s0.y};*emitted=1;}
 if(m->state==2){if(m->algorithm==PLR_OPTIMAL)m->sint=plr_intersection(m->low,m->high);
 *out=segment(m->s0,m->sint,m->low,m->high,DBL_MAX);*emitted=1;}
 m->finished=1;
 if(*emitted&&(!isfinite(out->slope)||!isfinite(out->intercept))){m->failed=1;*emitted=0;return PLR_NUMERIC;}
#ifdef TSCB_INSTRUMENT
 last_instrument.total_values = m->values;
 last_instrument.segment_count = m->instrument_segments + *emitted;
#endif
 return PLR_OK;
}
int plr_c_stream_reset(plr_c_stream*m){
 if(!m)return PLR_INVALID;m->state=m->finished=m->failed=0;m->values=0;m->last=0;
#ifdef TSCB_INSTRUMENT
 m->instrument_segments = 0;
#endif
 m->upper.begin=m->upper.end=m->lower.begin=m->lower.end=0;return PLR_OK;
}
size_t plr_c_stream_values(const plr_c_stream*m){return m?m->values:0;}
void plr_c_stream_free(plr_c_stream*m){if(m){free(m->upper.p);free(m->lower.p);free(m);}}
int plr_c_fit_events(const double*x,const double*v,size_t n,double g,int a,plr_segment*out,size_t cap,size_t*count,size_t*emission_rows){
 int e=plr_validate(v,n,g,a,out,cap,count);if(e)return e;
 if(x)for(size_t i=0;i<n;i++)if(!plr_point_valid(x[i],v[i],g)||(i&&x[i]<=x[i-1]))return PLR_INVALID;
 plr_c_stream*m=NULL;e=plr_c_stream_create(g,a,n,&m);if(e)return e;
 size_t k=0;plr_segment seg;int emitted;
 for(size_t i=0;i<n;i++){
     e=plr_c_stream_process(m,x?x[i]:(double)i,v[i],&seg,&emitted);
     if(e)goto done;
     if(emitted){if(emission_rows)emission_rows[k]=i;out[k++]=seg;}
 }
 e=plr_c_stream_finish(m,&seg,&emitted);
 if(!e){if(emitted){if(emission_rows)emission_rows[k]=n;out[k++]=seg;}*count=k;}
 done:plr_c_stream_free(m);return e;
}
int plr_c_fit_xy(const double*x,const double*v,size_t n,double g,int a,plr_segment*out,size_t cap,size_t*count){
 return plr_c_fit_events(x,v,n,g,a,out,cap,count,NULL);
}
int plr_c_fit(const double*v,size_t n,double g,int a,plr_segment*out,size_t cap,size_t*count){return plr_c_fit_xy(NULL,v,n,g,a,out,cap,count);}
