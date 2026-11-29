#include "xor2.h"
#include <limits.h>
#include <stdlib.h>
#include <string.h>
_Static_assert(CHAR_BIT==8, "8 bit bytes required");
_Static_assert(sizeof(x2_sample)==24, "24 byte sample layout required");

static unsigned leading(uint64_t x) {
#if defined(__GNUC__) || defined(__clang__)
    return x ? (unsigned)__builtin_clzll(x) : 64;
#else
    unsigned n=0; if(!x) return 64;
    for(;!(x&(UINT64_C(1)<<63));x<<=1) ++n; return n;
#endif
}
static unsigned trailing(uint64_t x) {
#if defined(__GNUC__) || defined(__clang__)
    return x ? (unsigned)__builtin_ctzll(x) : 64;
#else
    unsigned n=0; if(!x) return 64;
    for(;!(x&1);x>>=1) ++n; return n;
#endif
}
static uint64_t mask(unsigned n) { return n==64 ? UINT64_MAX : (UINT64_C(1)<<n)-1; }
static uint64_t time_bits(int64_t t) { uint64_t u; memcpy(&u,&t,8); return u; }
static int64_t signed_bits(uint64_t u) { int64_t t; memcpy(&t,&u,8); return t; }
static uint64_t be64(const uint8_t *p) {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__ && (defined(__GNUC__) || defined(__clang__))
    uint64_t u; memcpy(&u,p,8); return __builtin_bswap64(u);
#else
    uint64_t u=0; unsigned j; for(j=0;j<8;++j) u=(u<<8)|p[j]; return u;
#endif
}
static void store_be64(uint8_t *p, uint64_t u) {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__ && (defined(__GNUC__) || defined(__clang__))
    u=__builtin_bswap64(u); memcpy(p,&u,8);
#else
    unsigned j; for(j=0;j<8;++j) p[j]=(uint8_t)(u>>(56-8*j));
#endif
}
typedef struct { uint8_t *p; uint64_t acc; unsigned used; } writer;
static void put(writer *w,uint64_t value,unsigned n) {
    unsigned space=64-w->used;
    if(!n) return;
    value&=mask(n);
    if(n<space) { w->acc|=value<<(space-n); w->used+=n; }
    else {
        store_be64(w->p,w->acc|(value>>(n-space))); w->p+=8;
        n-=space; w->used=n; w->acc=n?value<<(64-n):0;
    }
}
static void uvarint(writer *w,uint64_t x) {
    while(x>=128) { put(w,(x&127)|128,8); x>>=7; }
    put(w,x,8);
}
/* Prometheus small signed buckets have the asymmetric range
 * [-(2^(b-1)-1), +2^(b-1)], unlike conventional sign extension. */
static int fits(uint64_t u,unsigned b) {
    int64_t v=signed_bits(u),half=INT64_C(1)<<(b-1);
    return v>=-half+1 && v<=half;
}
/* ST varbit buckets use asymmetric signed ranges, unlike XOR2 DOD. */
static void signed_varint(writer *w,uint64_t x) {
    uvarint(w,(x<<1)^((x>>63)?UINT64_MAX:0));
}
static void st_put(writer *w,uint64_t x) {
    static const unsigned widths[]={3,6,9,12,18,25,56};
    unsigned j;
    if(!x) { put(w,0,1); return; }
    for(j=0;j<7;++j) if(fits(x,widths[j])) {
        unsigned prefix=j+2;
        put(w,(UINT64_C(1)<<prefix)-2,prefix); put(w,x,widths[j]); return;
    }
    put(w,255,8); put(w,x,64);
}
static int dod_fits(uint64_t x,unsigned width) {
    int64_t v=signed_bits(x),half=INT64_C(1)<<(width-1);
    return v>=-half && v<half;
}
/* known=1 omits unchanged and stale tokens: their joint prefix handled them. */
static void value_put(writer *w,uint64_t value,uint64_t baseline,
                      unsigned *lz,unsigned *tz,int known) {
    uint64_t x=baseline^value;
    if(!known) {
        if(value==X2_STALE_NAN) { put(w,7,3); return; }
        if(!x) { put(w,0,1); return; }
    }
    {
        unsigned a=leading(x),b=trailing(x);
        if(a>31) a=31;
        if(*lz!=255 && a>=*lz && b>=*tz) {
            put(w,known?0:2,known?1:2); put(w,x>>*tz,64-*lz-*tz);
        } else {
            unsigned significant=64-a-b;
            put(w,known?1:6,known?1:3); put(w,a,5); put(w,significant,6);
            put(w,x>>b,significant); *lz=a; *tz=b;
        }
    }
}
#ifndef X2_STREAM_ONLY
x2_status x2_compress_bound(size_t n,size_t *bound) {
    if(!bound) return X2_INVALID;
    *bound=0; if(n>65535) return X2_LIMIT;
    /* Any sample <=230 bits: second timestamp varint80 + value78 + ST72.
     * The first is <=224 bits and later samples <=219. */
    *bound=3+(n*230+7)/8; return X2_OK;
}
x2_status x2_compress(const x2_sample *values,size_t n,x2_buffer *out) {
    size_t bound,i; uint64_t prev_t=0,baseline=0,prev_delta=0,prev_st=0,st_diff=0;
    unsigned lz=255,tz=0,active=0; uint8_t *p; writer w; x2_status status;
    if(!out) return X2_INVALID;
    memset(out,0,sizeof(*out)); if(!values && n) return X2_INVALID;
    status=x2_compress_bound(n,&bound); if(status!=X2_OK) return status;
    p=(uint8_t*)malloc(bound); if(!p) return X2_NOMEM;
    p[0]=(uint8_t)(n>>8); p[1]=(uint8_t)n; p[2]=0;
    w.p=p+3; w.acc=0; w.used=0;
    for(i=0;i<n;++i) {
        uint64_t t=time_bits(values[i].timestamp),v=values[i].bits;
        uint64_t st=time_bits(values[i].start_timestamp),delta=t-prev_t;
        if(!i) {
            signed_varint(&w,t); put(&w,v,64);
            if(st) { p[2]=128; signed_varint(&w,t-st); }
        } else {
            if(i==1) { uvarint(&w,delta); value_put(&w,v,baseline,&lz,&tz,0); }
            else {
                uint64_t d=delta-prev_delta;
                if(!d) {
                    if(v==X2_STALE_NAN) put(&w,31,5);
                    else if(v==baseline) put(&w,0,1);
                    else { put(&w,2,2); value_put(&w,v,baseline,&lz,&tz,1); }
                } else {
                    if(dod_fits(d,13)) { put(&w,6,3); put(&w,d,13); }
                    else if(dod_fits(d,20)) { put(&w,14,4); put(&w,d,20); }
                    else { put(&w,30,5); put(&w,d,64); }
                    value_put(&w,v,baseline,&lz,&tz,0);
                }
            }
            if(active) {
                uint64_t next=prev_t-st; st_put(&w,next-st_diff); st_diff=next;
            } else if(st!=prev_st || i==127) {
                active=(unsigned)i; p[2]|=(uint8_t)active;
                st_diff=prev_t-st; st_put(&w,st_diff);
            }
        }
        if(v!=X2_STALE_NAN) baseline=v;
        prev_t=t; prev_st=st; prev_delta=i?delta:0;
    }
    while(w.used) {
        *w.p++=(uint8_t)(w.acc>>56); w.acc<<=8; w.used=w.used>8?w.used-8:0;
    }
    out->data=p; out->size=(size_t)(w.p-p); return X2_OK;
}
#endif
typedef struct { const uint8_t *p; size_t bytes,remaining; uint64_t acc; unsigned avail; int bad; } reader;
static uint64_t get(reader *r,unsigned n) {
    uint64_t result=0;
    if(n>64 || n>r->remaining) { r->bad=1; return 0; }
    r->remaining-=n;
    while(n) {
        unsigned take;
        if(!r->avail) {
            unsigned j,bytes=r->bytes>=8?8:(unsigned)r->bytes;
            if(bytes==8) { r->acc=be64(r->p); r->p+=8; }
            else { r->acc=0; for(j=0;j<bytes;++j) r->acc=(r->acc<<8)|*r->p++; }
            r->bytes-=bytes; r->avail=bytes*8;
        }
        take=n<r->avail?n:r->avail;
        if(take==64) result=r->acc;
        else result=(result<<take)|((r->acc>>(r->avail-take))&mask(take));
        r->avail-=take; n-=take;
    }
    return result;
}
static uint64_t get_uvarint(reader *r) {
    uint64_t value=0; unsigned j;
    for(j=0;j<10;++j) {
        uint64_t b=get(r,8);
        if(r->bad || (j==9 && b>1)) { r->bad=1; return 0; }
        value|=(b&127)<<(7*j);
        if(b<128) return value;
    }
    r->bad=1; return 0;
}

static uint64_t get_signed_varint(reader *r) {
    uint64_t zig=get_uvarint(r); return (zig>>1)^((zig&1)?UINT64_MAX:0);
}
static uint64_t st_get(reader *r) {
    static const unsigned widths[]={0,3,6,9,12,18,25,56,64};
    unsigned ones=0,width; uint64_t x;
    while(ones<8 && get(r,1)) ++ones;
    width=widths[ones]; if(!width) return 0;
    x=get(r,width);
    if(width<64 && x>(UINT64_C(1)<<(width-1))) x-=UINT64_C(1)<<width;
    return x;
}
static uint64_t value_get(reader *r,uint64_t *baseline,unsigned *lz,unsigned *tz,int known) {
    unsigned is_new,sig; uint64_t x,value;
    if(known) is_new=(unsigned)get(r,1);
    else {
        if(!get(r,1)) return *baseline;
        if(!get(r,1)) is_new=0;
        else { if(get(r,1)) return X2_STALE_NAN; is_new=1; }
    }
    if(is_new) {
        *lz=(unsigned)get(r,5); sig=(unsigned)get(r,6); if(!sig) sig=64;
        if(*lz+sig>64) { r->bad=1; return 0; } *tz=64-*lz-sig;
    } else {
        if(*lz==255) { r->bad=1; return 0; } sig=64-*lz-*tz;
    }
    x=get(r,sig); if(!x) { r->bad=1; return 0; }
    value=*baseline^(x<<*tz); *baseline=value; return value;
}
#ifndef X2_STREAM_ONLY
x2_status x2_decompress(const uint8_t *p,size_t bytes,size_t max_values,x2_array *out) {
    size_t count,i; x2_sample *values=NULL; unsigned active,lz=0,tz=0; reader r;
    uint64_t time=0,baseline=0,delta=0,st=0,st_diff=0;
    if(!out) return X2_INVALID;
    memset(out,0,sizeof(*out)); if(!p && bytes) return X2_INVALID;
    if(bytes<3) return X2_TRUNCATED;
    count=((size_t)p[0]<<8)|p[1]; if(count>max_values) return X2_LIMIT;
    if(bytes-3>SIZE_MAX/8) return X2_OVERFLOW;
    active=p[2]&127U;
    if((active && active>=count) || (!count && p[2])) return X2_CORRUPT;
    if(count && ((bytes-3)*8<72 || count-1>(bytes-3)*8-72)) return X2_TRUNCATED;
    if(count) { values=(x2_sample*)malloc(count*sizeof(*values)); if(!values) return X2_NOMEM; }
    r.p=p+3; r.bytes=bytes-3; r.remaining=(bytes-3)*8; r.acc=0; r.avail=0; r.bad=0;
    for(i=0;i<count;++i) {
        uint64_t v,prev_t=time;
        if(!i) {
            time=get_signed_varint(&r); v=get(&r,64);
            if(v!=X2_STALE_NAN) baseline=v;
            if(p[2]&128U) st=time-get_signed_varint(&r);
        } else {
            if(i==1) { delta=get_uvarint(&r); time+=delta; v=value_get(&r,&baseline,&lz,&tz,0); }
            else {
                unsigned ones=0; while(ones<5 && get(&r,1)) ++ones;
                if(ones==0) { time+=delta; v=baseline; }
                else if(ones==1) { time+=delta; v=value_get(&r,&baseline,&lz,&tz,1); }
                else if(ones==5) { time+=delta; v=X2_STALE_NAN; }
                else {
                    unsigned width=ones==2?13:ones==3?20:64; uint64_t d=get(&r,width);
                    if(width<64 && d>=(UINT64_C(1)<<(width-1))) d-=UINT64_C(1)<<width;
                    delta+=d; time+=delta; v=value_get(&r,&baseline,&lz,&tz,0);
                }
            }
            if(active && i>=active) {
                uint64_t d=st_get(&r); st_diff=i==active?d:st_diff+d; st=prev_t-st_diff;
            }
        }
        if(r.bad) goto corrupt;
        values[i].timestamp=signed_bits(time); values[i].bits=v; values[i].start_timestamp=signed_bits(st);
    }
    if(r.remaining>=8 || get(&r,(unsigned)r.remaining) || r.bad) goto corrupt;
    out->data=values; out->count=count; return X2_OK;
corrupt:
    free(values); return X2_CORRUPT;
}
#define VALUES_MAGIC "X2V1"
#define VALUE_PUT(w,v,b,l,t) value_put(w,v,b,l,t,0)
#define VALUE_GET(r,b,l,t) value_get(r,b,l,t,0)
#define KEEP_BASELINE(v) ((v) != X2_STALE_NAN)
#include "gorilla_values.inc"

void x2_free(void *p) { free(p); }
const char *x2_strerror(x2_status s) {
    switch(s) {
    case X2_OK:return "success"; case X2_INVALID:return "invalid argument";
    case X2_NOMEM:return "allocation failed"; case X2_OVERFLOW:return "size overflow";
    case X2_TRUNCATED:return "truncated chunk"; case X2_CORRUPT:return "corrupt chunk";
    case X2_LIMIT:return "sample count exceeds limit"; default:return "unknown status";
    }
}

#endif /* X2_STREAM_ONLY */
