#include "chimp.h"
#include <limits.h>
#include <stdlib.h>
#include <string.h>

#ifdef TSCB_INSTRUMENT
#include "counters.h"
__attribute__((visibility("hidden"))) void bb_chimp_publish_instrument(bb_xor_counters);
#ifndef CP_STREAM_ONLY
static BB_INSTRUMENT_TLS bb_xor_counters last_instrument;
void bb_chimp_publish_instrument(bb_xor_counters counters) { last_instrument = counters; }
BB_INSTRUMENT_GETTER("{" BB_INSTRUMENT_FIELD(total_values) "," BB_INSTRUMENT_FIELD(leading_zeros_sum) "," BB_INSTRUMENT_FIELD(trailing_zeros_sum) "," BB_INSTRUMENT_FIELD(xor_zero_count) "}",
    last_instrument.total_values, last_instrument.leading_zeros_sum, last_instrument.trailing_zeros_sum, last_instrument.xor_zero_count)
#endif
#endif
_Static_assert(CHAR_BIT == 8, "8-bit bytes required");
static const unsigned char levels[8] = {0,8,12,16,18,20,22,24};
static const unsigned char codes[64] = {
    0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,
    3,3,4,4,5,5,6,6,7,7,7,7,7,7,7,7,
    7,7,7,7,7,7,7,7,7,7,7,7,7,7,7,7,
    7,7,7,7,7,7,7,7,7,7,7,7,7,7,7,7
};
static unsigned clz64(uint64_t x) {
#if defined(__GNUC__) || defined(__clang__)
    return x ? (unsigned)__builtin_clzll(x) : 64;
#else
    unsigned n=0; if (!x) return 64;
    while (!(x & (UINT64_C(1)<<63))) { ++n; x<<=1; } return n;
#endif
}
static unsigned ctz64(uint64_t x) {
#if defined(__GNUC__) || defined(__clang__)
    return x ? (unsigned)__builtin_ctzll(x) : 64;
#else
    unsigned n=0; if (!x) return 64;
    while (!(x&1)) { ++n; x>>=1; } return n;
#endif
}
static uint64_t mask64(unsigned n) {
    return n==64 ? UINT64_MAX : (UINT64_C(1)<<n)-1;
}
static uint64_t get_be64(const uint8_t *p) {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__ && (defined(__GNUC__) || defined(__clang__))
    uint64_t v; memcpy(&v,p,8); return __builtin_bswap64(v);
#else
    uint64_t v=0; unsigned j;
    for(j=0;j<8;++j) v=(v<<8)|p[j]; return v;
#endif
}
static void put_be64(uint8_t *p, uint64_t x) {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__ && (defined(__GNUC__) || defined(__clang__))
    x=__builtin_bswap64(x); memcpy(p,&x,8);
#else
    unsigned i; for (i=0;i<8;++i) p[i]=(uint8_t)(x>>(56-8*i));
#endif
}
static cp_status validate(cp_options o, unsigned *lg) {
    unsigned k=0,n=o.window;
    if ((o.algorithm!=CP_CHIMP && o.algorithm!=CP_CHIMPN) ||
        (o.width!=32 && o.width!=64) || !n || n>4096 || (n&(n-1)) ||
        (o.algorithm==CP_CHIMP && n!=1)) return CP_INVALID;
    while(n>1) { n>>=1; ++k; } *lg=k; return CP_OK;
}
#ifndef CP_STREAM_ONLY
cp_status cp_compress_bound(size_t n, cp_options o, size_t *bound) {
    unsigned lg; size_t bits;
    if (!bound || validate(o,&lg)!=CP_OK) return CP_INVALID;
    *bound=0;
    /* Include the encoded sentinel and close()'s extra zero bit. */
    if (n>(SIZE_MAX-8)/(o.width+5)-1 || n>SIZE_MAX/(o.width/8)) return CP_OVERFLOW;
    bits=(n+1)*(o.width+5)+1;
    *bound=(bits+7)/8; return CP_OK;
}
#endif
typedef struct { uint8_t *p; uint64_t acc,bits; unsigned used; } writer;
static void write_bits(writer *w, uint64_t x, unsigned n) {
    unsigned space=64-w->used;
    if (!n) return;
    w->bits+=n; x&=mask64(n);
    if (n<space) { w->acc|=x<<(space-n); w->used+=n; }
    else {
        put_be64(w->p,w->acc|(x>>(n-space))); w->p+=8;
        n-=space; w->used=n;
        w->acc=n ? x<<(64-n) : 0;
    }
}
static void finish(writer *w) {
    while(w->used) {
        *w->p++=(uint8_t)(w->acc>>56); w->acc<<=8;
        w->used=w->used>8 ? w->used-8 : 0;
    }
}
static uint64_t load_word(const void *p, size_t i, unsigned width) {
    if(width==64) { uint64_t v; memcpy(&v,(const uint8_t*)p+8*i,8); return v; }
    else { uint32_t v; memcpy(&v,(const uint8_t*)p+4*i,4); return v; }
}
static void store_word(void *p, size_t i, unsigned width, uint64_t v) {
    if(width==64) memcpy((uint8_t*)p+8*i,&v,8);
    else { uint32_t u=(uint32_t)v; memcpy((uint8_t*)p+4*i,&u,4); }
}
#ifndef CP_STREAM_ONLY
cp_status cp_compress_ex(const void *values, size_t count, cp_options o, cp_buffer *out,
                         uint64_t *data_bits, uint64_t *stream_bits) {
    size_t bound,i,*indices=NULL; uint64_t *ring=NULL,prev=0;
    unsigned lg=0,stored=65,base=o.width==64?6:5,threshold,ringmask,keymask=0;
    uint8_t *frame; writer w; cp_status st;
    if(data_bits) *data_bits=0;
    if(stream_bits) *stream_bits=0;
    if(!out) return CP_INVALID;
    memset(out,0,sizeof(*out));
    if(!values && count) return CP_INVALID;
    st=cp_compress_bound(count,o,&bound); if(st!=CP_OK) return st;
    (void)validate(o,&lg); threshold=base+lg; ringmask=o.window-1;
    frame=(uint8_t*)malloc(bound); if(!frame) return CP_NOMEM;
    w.p=frame; w.acc=0; w.bits=0; w.used=0;
    if(o.algorithm==CP_CHIMPN) {
        keymask=(1u<<(threshold+1))-1;
        /* Zero initialization intentionally matches the Java initial-index
         * behavior: unseen keys may consider slot 0 while still in window. */
        indices=(size_t*)calloc((size_t)keymask+1,sizeof(size_t));
        ring=(uint64_t*)calloc(o.window,sizeof(uint64_t));
        if(!indices || !ring) { free(indices); free(ring); free(frame); return CP_NOMEM; }
    }
#ifdef TSCB_INSTRUMENT
    bb_xor_counters instrument = {.total_values = count};
#endif
    for(i=0;i<=count;++i) {
        const uint64_t sentinel=o.width==64 ? UINT64_C(0x7ff8000000000000) : UINT64_C(0x7fc00000);
        uint64_t value=i==count ? sentinel : load_word(values,i,o.width),x;
        if(i<count && value==sentinel) {
            free(indices); free(ring); free(frame); return CP_RESERVED;
        }
        if(i==count && data_bits) *data_bits=w.bits;
        unsigned ref=0,tz=0,code,lz,key=0;
        if(!i) { write_bits(&w,value,o.width); }
        else {
            x=prev^value;
            if(o.algorithm==CP_CHIMPN) {
                size_t candidate=indices[(unsigned)value&keymask];
                ref=(unsigned)((i-1)&ringmask);
                if(i-1-candidate<o.window) {
                    uint64_t trial=value^ring[candidate&ringmask];
                    tz=ctz64(trial); if(o.width==32 && !trial) tz=32;
                    if(tz>threshold) { ref=(unsigned)(candidate&ringmask); x=trial; }
                }
                /* Upstream binary32 recomputes trailing zeros of fallback;
                 * binary64 deliberately keeps the candidate's tz. */
                if(o.width==32) tz=x ? ctz64(x) : 32;
            } else tz=ctz64(x);
#ifdef TSCB_INSTRUMENT
            if(i<count) bb_instrument_xor(&instrument, x, o.width);
#endif
            if(!x) {
                write_bits(&w,0,2);
                if(o.algorithm==CP_CHIMPN) write_bits(&w,ref,lg);
                stored=65;
            } else {
                code=codes[clz64(x)-(64-o.width)]; lz=levels[code];
                if(tz>threshold) {
                    unsigned significant=o.width-lz-tz;
                    write_bits(&w,1,2);
                    if(o.algorithm==CP_CHIMPN) write_bits(&w,ref,lg);
                    write_bits(&w,code,3); write_bits(&w,significant,base);
                    write_bits(&w,x>>tz,significant); stored=65;
                } else if(stored==lz) {
                    write_bits(&w,2,2); write_bits(&w,x,o.width-lz);
                } else {
                    write_bits(&w,24+code,5); write_bits(&w,x,o.width-lz); stored=lz;
                }
            }
        }
        if(o.algorithm==CP_CHIMPN) {
            key=(unsigned)value&keymask;
            ring[i&ringmask]=value; indices[key]=i;
        }
        prev=value;
    }
    write_bits(&w,0,1); /* Exactly upstream close(): sentinel, zero, byte padding. */
#ifdef TSCB_INSTRUMENT
    bb_chimp_publish_instrument(instrument);
#endif
    if(stream_bits) *stream_bits=w.bits;
    finish(&w); free(indices); free(ring);
    out->size=(size_t)((w.bits+7)/8); out->data=frame;
    return CP_OK;
}
cp_status cp_compress(const void *values, size_t count, cp_options o, cp_buffer *out) {
    return cp_compress_ex(values,count,o,out,NULL,NULL);
}
#endif
typedef struct {
    const uint8_t *p; size_t bytes; uint64_t remaining,acc; unsigned avail;
    int bad;
} reader;
static uint64_t read_bits(reader *r, unsigned n) {
    uint64_t v=0; unsigned need=n;
    if(n>64 || n>r->remaining) { r->bad=1; return 0; }
    r->remaining-=n;
    while(need) {
        unsigned take;
        if(!r->avail) {
            unsigned j,bytes=r->bytes>=8?8:(unsigned)r->bytes;
            r->acc=0;
            if(bytes==8) { r->acc=get_be64(r->p); r->p+=8; }
            else for(j=0;j<bytes;++j) r->acc=(r->acc<<8)|*r->p++;
            r->bytes-=bytes; r->avail=bytes*8;
        }
        take=need<r->avail?need:r->avail;
        if(take==64) v=r->acc;
        else v=(v<<take)|((r->acc>>(r->avail-take))&mask64(take));
        r->avail-=take; need-=take;
    }
    return v;
}
#ifndef CP_STREAM_ONLY
cp_status cp_decompress(const uint8_t *p, size_t n, cp_options options,
                        size_t max_values, cp_array *out) {
    cp_status st; void *data=NULL; uint64_t *ring=NULL,prev=0;
    size_t i=0,capacity=0; unsigned lg=0,stored=65,ringmask,width,base; reader r;
    if(!out) return CP_INVALID;
    memset(out,0,sizeof(*out));
    if(!p && n) return CP_INVALID;
    st=validate(options,&lg); if(st!=CP_OK) return st;
    width=options.width; base=width==64?6:5; ringmask=options.window-1;
    if(n>UINT64_MAX/8) return CP_OVERFLOW;
    if(n<width/8+1) return CP_TRUNCATED;
    if(options.algorithm==CP_CHIMPN) {
        ring=(uint64_t*)calloc(options.window,sizeof(uint64_t));
        if(!ring) return CP_NOMEM;
    }
    r.p=p; r.bytes=n; r.remaining=(uint64_t)n*8;
    r.acc=0; r.avail=0; r.bad=0;
    for(;;++i) {
        uint64_t value=prev,x=0; unsigned flag,ref=0;
        if(!i) value=read_bits(&r,width);
        else {
            flag=(unsigned)read_bits(&r,2);
            if(flag<2 && ring) {
                ref=(unsigned)read_bits(&r,lg);
                if(i<options.window && ref>=i) goto corrupt;
                value=ring[ref];
            }
            if(flag==0) stored=65;
            else if(flag==1) {
                unsigned lz=levels[read_bits(&r,3)],sig=(unsigned)read_bits(&r,base),tz;
                if(!sig || sig>width-lz) goto corrupt;
                tz=width-lz-sig;
                /* binary32 ChimpN fallback can have exactly this threshold;
                 * every 01 token still has strictly more trailing zeros. */
                if(tz<=base+(ring?lg:0)) goto corrupt;
                x=read_bits(&r,sig);
                if(!(x&1)) goto corrupt;
                value^=x<<tz; stored=65;
            } else {
                if(flag==3) stored=levels[read_bits(&r,3)];
                else if(stored>24) goto corrupt;
                x=read_bits(&r,width-stored);
                if(!x) goto corrupt;
                value^=x;
            }
        }
        if(r.bad) goto corrupt;
        if(value==(width==64 ? UINT64_C(0x7ff8000000000000) : UINT64_C(0x7fc00000))) {
            if(read_bits(&r,1) || r.bad || r.remaining>=8) goto corrupt;
            if(read_bits(&r,(unsigned)r.remaining) || r.bad) goto corrupt;
            free(ring); out->data=data; out->count=i; out->options=options;
            return CP_OK;
        }
        if(i>=max_values) { st=CP_LIMIT; goto failed; }
        if(i==capacity) {
            size_t next=capacity ? (capacity>SIZE_MAX/2 ? SIZE_MAX : capacity*2) : 64;
            void *grown;
            if(next>max_values) next=max_values;
            if(next<=i || next>SIZE_MAX/(width/8)) { st=CP_OVERFLOW; goto failed; }
            grown=realloc(data,next*(width/8));
            if(!grown) { st=CP_NOMEM; goto failed; }
            data=grown; capacity=next;
        }
        store_word(data,i,width,value); prev=value;
        if(ring) ring[i&ringmask]=value;
    }
corrupt:
    st=CP_CORRUPT;
failed:
    free(ring); free(data); return st;
}
#endif
#ifndef CP_STREAM_ONLY
void cp_free(void *p) { free(p); }
const char *cp_strerror(cp_status s) {
    switch(s) {
        case CP_OK: return "success"; case CP_INVALID: return "invalid argument";
        case CP_NOMEM: return "allocation failed"; case CP_OVERFLOW: return "size overflow";
        case CP_TRUNCATED: return "truncated frame"; case CP_CORRUPT: return "corrupt frame";
        case CP_LIMIT: return "decoded count exceeds limit";
        case CP_RESERVED: return "canonical NaN is reserved as end marker";
        default: return "unknown status";
    }
}

#endif
