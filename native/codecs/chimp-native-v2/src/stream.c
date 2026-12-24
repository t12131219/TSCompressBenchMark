/* Shared C incremental extension; legacy C/C++ batch cores stay independent.
 * Uses the existing C token decisions and bit helpers, without buffering
 * the input or calling batch compression per append. */
#define CP_STREAM_ONLY
#include "chimp.c"
struct cp_encoder {
    cp_options o; size_t limit,count,capacity,*indices;
    uint64_t *ring,prev; unsigned lg,stored,base,threshold,ringmask,keymask;
    uint8_t *frame; writer w; int closed;
#ifdef TSCB_INSTRUMENT
    bb_xor_counters instrument;
#endif
};
static void stream_value(cp_encoder *s,uint64_t value) {

        uint64_t x;
        unsigned ref=0,tz=0,code,lz,key=0;
        if(!s->count) { write_bits(&s->w,value,s->o.width); }
        else {
            x=s->prev^value;
            if(s->o.algorithm==CP_CHIMPN) {
                size_t candidate=s->indices[(unsigned)value&s->keymask];
                ref=(unsigned)((s->count-1)&s->ringmask);
                if(s->count-1-candidate<s->o.window) {
                    uint64_t trial=value^s->ring[candidate&s->ringmask];
                    tz=ctz64(trial); if(s->o.width==32 && !trial) tz=32;
                    if(tz>s->threshold) { ref=(unsigned)(candidate&s->ringmask); x=trial; }
                }
                /* Upstream binary32 recomputes trailing zeros of fallback;
                 * binary64 deliberately keeps the candidate's tz. */
                if(s->o.width==32) tz=x ? ctz64(x) : 32;
            } else tz=ctz64(x);
#ifdef TSCB_INSTRUMENT
            uint64_t sentinel=s->o.width==64?UINT64_C(0x7ff8000000000000):UINT64_C(0x7fc00000);
            if(value!=sentinel) bb_instrument_xor(&s->instrument, x, s->o.width);
#endif
            if(!x) {
                write_bits(&s->w,0,2);
                if(s->o.algorithm==CP_CHIMPN) write_bits(&s->w,ref,s->lg);
                s->stored=65;
            } else {
                code=codes[clz64(x)-(64-s->o.width)]; lz=levels[code];
                if(tz>s->threshold) {
                    unsigned significant=s->o.width-lz-tz;
                    write_bits(&s->w,1,2);
                    if(s->o.algorithm==CP_CHIMPN) write_bits(&s->w,ref,s->lg);
                    write_bits(&s->w,code,3); write_bits(&s->w,significant,s->base);
                    write_bits(&s->w,x>>tz,significant); s->stored=65;
                } else if(s->stored==lz) {
                    write_bits(&s->w,2,2); write_bits(&s->w,x,s->o.width-lz);
                } else {
                    write_bits(&s->w,24+code,5); write_bits(&s->w,x,s->o.width-lz); s->stored=lz;
                }
            }
        }
        if(s->o.algorithm==CP_CHIMPN) {
            key=(unsigned)value&s->keymask;
            s->ring[s->count&s->ringmask]=value; s->indices[key]=s->count;
        }
        s->prev=value;
    
    ++s->count;
}
cp_status cp_encoder_create(cp_options o,size_t limit,cp_encoder **out) {
    unsigned lg; size_t bound; cp_status status;
    cp_encoder *s;
    if(!out) return CP_INVALID;
    *out=NULL;
    status=cp_compress_bound(limit,o,&bound); if(status!=CP_OK) return status;
    (void)validate(o,&lg);
    s=(cp_encoder*)calloc(1,sizeof(*s)); if(!s) return CP_NOMEM;
    s->o=o; s->limit=limit; s->lg=lg; s->base=o.width==64?6:5;
    s->threshold=s->base+lg; s->ringmask=o.window-1;
    if(o.algorithm==CP_CHIMPN) {
        s->keymask=(1u<<(s->threshold+1))-1;
        s->indices=(size_t*)calloc((size_t)s->keymask+1,sizeof(size_t));
        s->ring=(uint64_t*)calloc(o.window,sizeof(uint64_t));
        if(!s->indices || !s->ring) { cp_encoder_destroy(s); return CP_NOMEM; }
    }
    s->frame=(uint8_t*)calloc(40,1); s->capacity=40;
    if(!s->frame) { cp_encoder_destroy(s); return CP_NOMEM; }
    (void)cp_encoder_reset(s); *out=s; return CP_OK;
}
cp_status cp_encoder_reset(cp_encoder *s) {
    if(!s) return CP_INVALID;
    if(s->indices) memset(s->indices,0,((size_t)s->keymask+1)*sizeof(size_t));
    if(s->ring) memset(s->ring,0,s->o.window*sizeof(uint64_t));
#ifdef TSCB_INSTRUMENT
    s->instrument=(bb_xor_counters){0};
#endif
    s->count=0; s->prev=0; s->stored=65; s->closed=0;
    s->w.p=s->frame;
    s->w.bits=0; s->w.acc=0; s->w.used=0; return CP_OK;
}
cp_status cp_encoder_append(cp_encoder *s,const void *values,size_t count) {
    size_t bound,offset,newcap; uint8_t *p; cp_status st;
    if(!s || s->closed || (!values && count)) return CP_INVALID;
    if(count>s->limit-s->count) return CP_LIMIT;
    /* Entire append is transactional for reserved input. */
    for(size_t j=0;j<count;++j)
        if(load_word(values,j,s->o.width)==(s->o.width==64?UINT64_C(0x7ff8000000000000):UINT64_C(0x7fc00000))) return CP_RESERVED;
    st=cp_compress_bound(s->count+count,s->o,&bound); if(st!=CP_OK) return st;
    if(bound>s->capacity) {
        offset=(size_t)(s->w.p-s->frame); newcap=s->capacity;
        while(newcap<bound) { if(newcap>SIZE_MAX/2) {newcap=bound;break;} newcap*=2; }
        p=(uint8_t*)realloc(s->frame,newcap); if(!p) return CP_NOMEM;
        s->frame=p; s->capacity=newcap; s->w.p=p+offset;
    }
    for(size_t j=0;j<count;++j) stream_value(s,load_word(values,j,s->o.width));
    return CP_OK;
}
cp_status cp_encoder_progress(const cp_encoder *s,cp_progress *out) {
    if(!s || !out) return CP_INVALID;
    out->count=s->count; out->frame_capacity=s->capacity;
    out->model_bytes=s->ring ? s->o.window*sizeof(uint64_t)+((size_t)s->keymask+1)*sizeof(size_t):0;
    out->complete_payload_bytes=(size_t)(s->w.p-s->frame);
    out->payload_bits=s->w.bits; out->pending_bits=s->w.used; return CP_OK;
}
cp_status cp_encoder_finish_ex(cp_encoder *s,cp_buffer *out,uint64_t *data_bits,uint64_t *stream_bits) {
    size_t bound,bytes; uint8_t *p; uint64_t bits;
    if(data_bits) *data_bits=0;
    if(stream_bits) *stream_bits=0;
    if(!out) return CP_INVALID;
    memset(out,0,sizeof(*out)); if(!s || s->closed) return CP_INVALID;
    if(cp_compress_bound(s->count,s->o,&bound)!=CP_OK) return CP_OVERFLOW;
    p=(uint8_t*)malloc(bound); if(!p) return CP_NOMEM;
    bits=s->w.bits;
    stream_value(s,s->o.width==64?UINT64_C(0x7ff8000000000000):UINT64_C(0x7fc00000));
    --s->count; /* count remains the number of data words, excluding sentinel. */
#ifdef TSCB_INSTRUMENT
    s->instrument.total_values=s->count;
    bb_chimp_publish_instrument(s->instrument);
#endif
    write_bits(&s->w,0,1);
    if(data_bits) *data_bits=bits;
    if(stream_bits) *stream_bits=s->w.bits;
    finish(&s->w); bytes=(size_t)((s->w.bits+7)/8);
    memcpy(p,s->frame,bytes); s->closed=1; out->data=p; out->size=bytes; return CP_OK;
}
cp_status cp_encoder_finish(cp_encoder *s,cp_buffer *out) {
    return cp_encoder_finish_ex(s,out,NULL,NULL);
}
void cp_encoder_destroy(cp_encoder *s) {
    if(s) { free(s->indices); free(s->ring); free(s->frame); free(s); }
}
struct cp_reader {
    const uint8_t *frame; size_t bytes,index,limit; cp_options options;
    reader r; uint64_t prev,*ring; unsigned lg,stored,base,ringmask;
    cp_status failed; int ended;
};
cp_status cp_reader_open(const uint8_t *frame,size_t bytes,cp_options o,size_t limit,cp_reader **out) {
    unsigned lg; cp_status st; cp_reader *s;
    if(!out) return CP_INVALID;
    *out=NULL; if(!frame && bytes) return CP_INVALID;
    st=validate(o,&lg); if(st!=CP_OK) return st;
    if(bytes>UINT64_MAX/8) return CP_OVERFLOW;
    if(bytes<o.width/8+1) return CP_TRUNCATED;
    s=(cp_reader*)calloc(1,sizeof(*s)); if(!s) return CP_NOMEM;
    s->options=o; s->frame=frame; s->bytes=bytes; s->limit=limit;
    s->lg=lg; s->base=o.width==64?6:5; s->ringmask=o.window-1;
    if(o.algorithm==CP_CHIMPN) {
        s->ring=(uint64_t*)calloc(o.window,sizeof(uint64_t));
        if(!s->ring) {free(s);return CP_NOMEM;}
    }
    (void)cp_reader_reset(s); *out=s; return CP_OK;
}
cp_status cp_reader_reset(cp_reader *s) {
    if(!s) return CP_INVALID;
    s->index=0; s->prev=0; s->stored=65; s->failed=CP_OK; s->ended=0;
    if(s->ring) memset(s->ring,0,s->options.window*sizeof(uint64_t));
    s->r.p=s->frame; s->r.bytes=s->bytes; s->r.remaining=(uint64_t)s->bytes*8;
    s->r.acc=0; s->r.avail=0; s->r.bad=0; return CP_OK;
}
cp_status cp_reader_next(cp_reader *s,uint64_t *word,int *has_value) {
    uint64_t value,x=0; unsigned width,flag,ref=0;
    if(has_value) *has_value=0;
    if(!s || !word || !has_value) return CP_INVALID;
    if(s->failed) return s->failed;
    if(s->ended) return CP_OK;
    width=s->options.width; value=s->prev;
    if(!s->index) value=read_bits(&s->r,width);
    else {
        flag=(unsigned)read_bits(&s->r,2);
        if(flag<2 && s->ring) {
            ref=(unsigned)read_bits(&s->r,s->lg);
            if(s->index<s->options.window && ref>=s->index) goto corrupt;
            value=s->ring[ref];
        }
        if(flag==0) s->stored=65;
        else if(flag==1) {
            unsigned lz=levels[read_bits(&s->r,3)],sig=(unsigned)read_bits(&s->r,s->base),tz;
            if(!sig || sig>width-lz) goto corrupt;
            tz=width-lz-sig;
            if(tz<=s->base+(s->ring?s->lg:0)) goto corrupt;
            x=read_bits(&s->r,sig); if(!(x&1)) goto corrupt;
            value^=x<<tz; s->stored=65;
        } else {
            if(flag==3) s->stored=levels[read_bits(&s->r,3)];
            else if(s->stored>24) goto corrupt;
            x=read_bits(&s->r,width-s->stored); if(!x) goto corrupt;
            value^=x;
        }
    }
    if(s->r.bad) goto corrupt;
    if(value==(width==64?UINT64_C(0x7ff8000000000000):UINT64_C(0x7fc00000))) {
        if(read_bits(&s->r,1) || s->r.bad || s->r.remaining>=8) goto corrupt;
        if(read_bits(&s->r,(unsigned)s->r.remaining) || s->r.bad) goto corrupt;
        s->ended=1; return CP_OK;
    }
    if(s->index>=s->limit) {s->failed=CP_LIMIT;return CP_LIMIT;}
    s->prev=value; if(s->ring) s->ring[s->index&s->ringmask]=value;
    ++s->index; *word=value; *has_value=1; return CP_OK;
corrupt:
    s->failed=CP_CORRUPT; return CP_CORRUPT;
}
void cp_reader_destroy(cp_reader *s) { if(s) {free(s->ring);free(s);} }
