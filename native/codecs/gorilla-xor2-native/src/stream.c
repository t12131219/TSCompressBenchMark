/* Incremental extension derived from the selected C token loop. See NOTICE.
 * Reuse private bit/varint helpers without exporting the independent batch API. */
#define X2_STREAM_ONLY 1
#include "xor2.c"
struct x2_encoder {
    uint8_t *storage; size_t capacity,limit,count;
    writer w; uint64_t time,value,delta,st,st_diff; unsigned lz,tz,active; int closed;
};
struct x2_iterator {
    const uint8_t *data; size_t bytes,count,index,data_bits;
    reader r; uint64_t time,value,delta,baseline,st,st_diff; unsigned lz,tz,active;
    x2_status error; int validated;
};
static size_t stream_bound(size_t n) {return 3+(n*230+7)/8;}
x2_status x2_encoder_reset(x2_encoder *e) {
    if(!e) return X2_INVALID;
    e->count=0; e->time=e->value=e->delta=e->st=e->st_diff=0;e->active=0; e->lz=255; e->tz=0; e->closed=0;
    e->storage[0]=e->storage[1]=e->storage[2]=0;
    e->w.p=e->storage+3; e->w.acc=0; e->w.used=0; return X2_OK;
}
x2_status x2_encoder_create(size_t limit,x2_encoder **out) {
    x2_encoder *e;
    if(!out) return X2_INVALID;
    *out=NULL; if(limit>65535) return X2_LIMIT;
    e=(x2_encoder*)calloc(1,sizeof(*e)); if(!e) return X2_NOMEM;
    e->capacity=stream_bound(limit); e->limit=limit;
    e->storage=(uint8_t*)malloc(e->capacity); if(!e->storage) {free(e);return X2_NOMEM;}
    x2_encoder_reset(e); *out=e;return X2_OK;
}
x2_status x2_encoder_append(x2_encoder *e,const x2_sample *samples,size_t count) {
    size_t i;
    if(!e || (!samples && count) || e->closed) return X2_INVALID;
    if(count>e->limit-e->count) return X2_LIMIT; /* reject before state changes */
    for(i=0;i<count;++i) {
        size_t index=e->count;
        uint64_t t=time_bits(samples[i].timestamp),v=samples[i].bits;
        uint64_t st=time_bits(samples[i].start_timestamp),delta=t-e->time;
        if(!index) {
            signed_varint(&e->w,t); put(&e->w,v,64);
            if(st) { e->storage[2]=128; signed_varint(&e->w,t-st); }
        } else {
            if(index==1) { uvarint(&e->w,delta); value_put(&e->w,v,e->value,&e->lz,&e->tz,0); }
            else {
                uint64_t d=delta-e->delta;
                if(!d) {
                    if(v==X2_STALE_NAN) put(&e->w,31,5);
                    else if(v==e->value) put(&e->w,0,1);
                    else { put(&e->w,2,2); value_put(&e->w,v,e->value,&e->lz,&e->tz,1); }
                } else {
                    if(dod_fits(d,13)) { put(&e->w,6,3); put(&e->w,d,13); }
                    else if(dod_fits(d,20)) { put(&e->w,14,4); put(&e->w,d,20); }
                    else { put(&e->w,30,5); put(&e->w,d,64); }
                    value_put(&e->w,v,e->value,&e->lz,&e->tz,0);
                }
            }
            if(e->active) {
                uint64_t next=e->time-st; st_put(&e->w,next-e->st_diff); e->st_diff=next;
            } else if(st!=e->st || index==127) {
                e->active=(unsigned)index; e->storage[2]|=(uint8_t)e->active;
                e->st_diff=e->time-st; st_put(&e->w,e->st_diff);
            }
        }
        if(v!=X2_STALE_NAN) e->value=v;
        e->time=t; e->st=st; e->delta=index?delta:0;
        ++e->count;
    }
    return X2_OK;
}
x2_status x2_encoder_progress(const x2_encoder *e,size_t *n,size_t *bits,size_t *workspace) {
    if(!e || !n || !bits || !workspace) return X2_INVALID;
    *n=e->count;*bits=24+(size_t)(e->w.p-e->storage-3)*8+e->w.used;*workspace=e->capacity;return X2_OK;
}
x2_status x2_encoder_snapshot(const x2_encoder *e,x2_buffer *out) {
    size_t n,bits,workspace,size,offset;uint8_t *p;uint64_t acc;unsigned used;
    if(!out)return X2_INVALID;
    memset(out,0,sizeof(*out));if(!e)return X2_INVALID;
    x2_encoder_progress(e,&n,&bits,&workspace);size=(bits+7)/8;
    p=(uint8_t*)malloc(size);if(!p)return X2_NOMEM;
    offset=(size_t)(e->w.p-e->storage);memcpy(p,e->storage,offset);
    p[0]=(uint8_t)(n>>8);p[1]=(uint8_t)n;acc=e->w.acc;used=e->w.used;
    while(used) {p[offset++]=(uint8_t)(acc>>56);acc<<=8;used=used>8?used-8:0;}
    out->data=p;out->size=size;return X2_OK;
}
x2_status x2_encoder_finish(x2_encoder *e,x2_buffer *out) {
    x2_status s=x2_encoder_snapshot(e,out);if(s==X2_OK)e->closed=1;return s;
}
void x2_encoder_destroy(x2_encoder *e) {if(e){free(e->storage);free(e);}}
x2_status x2_iterator_reset(x2_iterator *it,const uint8_t *p,size_t bytes,size_t limit) {
    size_t count;
    if(!it)return X2_INVALID;
    memset(it,0,sizeof(*it));it->error=X2_INVALID;
    if(!p && bytes)return X2_INVALID;
    if(bytes<3)return it->error=X2_TRUNCATED;
    if(bytes-3>SIZE_MAX/8)return it->error=X2_OVERFLOW;
    count=((size_t)p[0]<<8)|p[1];if(count>limit)return it->error=X2_LIMIT;
    if(count && ((bytes-3)*8<72 || count-1>(bytes-3)*8-72))return it->error=X2_TRUNCATED;
    it->active=p[2]&127U;
    if((it->active && it->active>=count) || (!count && p[2]))return it->error=X2_CORRUPT;
    it->data=p;it->bytes=bytes;it->count=count;it->lz=0;
    it->r.p=p+3;it->r.bytes=bytes-3;it->r.remaining=(bytes-3)*8;
    it->error=X2_OK;return X2_OK;
}
x2_status x2_iterator_create(const uint8_t *p,size_t bytes,size_t limit,x2_iterator **out) {
    x2_iterator *it;x2_status s;
    if(!out)return X2_INVALID;
    *out=NULL;it=(x2_iterator*)malloc(sizeof(*it));if(!it)return X2_NOMEM;
    s=x2_iterator_reset(it,p,bytes,limit);if(s!=X2_OK){free(it);return s;}*out=it;return X2_OK;
}
x2_status x2_iterator_next(x2_iterator *it,x2_sample *out,int *present) {
    if(!present)return X2_INVALID;
    *present=0;if(!it || !out)return X2_INVALID;
    if(it->error!=X2_OK)return it->error;
    if(it->index==it->count) {
        if(!it->validated) {
            if(it->r.remaining>=8 || get(&it->r,(unsigned)it->r.remaining) || it->r.bad)return it->error=X2_CORRUPT;
            it->validated=1;
        }
        return X2_OK;
    }

        uint64_t v,prev_t=it->time;
        if(!it->index) {
            it->time=get_signed_varint(&it->r); v=get(&it->r,64);
            if(v!=X2_STALE_NAN) it->baseline=v;
            if(it->data[2]&128U) it->st=it->time-get_signed_varint(&it->r);
        } else {
            if(it->index==1) { it->delta=get_uvarint(&it->r); it->time+=it->delta; v=value_get(&it->r,&it->baseline,&it->lz,&it->tz,0); }
            else {
                unsigned ones=0; while(ones<5 && get(&it->r,1)) ++ones;
                if(ones==0) { it->time+=it->delta; v=it->baseline; }
                else if(ones==1) { it->time+=it->delta; v=value_get(&it->r,&it->baseline,&it->lz,&it->tz,1); }
                else if(ones==5) { it->time+=it->delta; v=X2_STALE_NAN; }
                else {
                    unsigned width=ones==2?13:ones==3?20:64; uint64_t d=get(&it->r,width);
                    if(width<64 && d>=(UINT64_C(1)<<(width-1))) d-=UINT64_C(1)<<width;
                    it->delta+=d; it->time+=it->delta; v=value_get(&it->r,&it->baseline,&it->lz,&it->tz,0);
                }
            }
            if(it->active && it->index>=it->active) {
                uint64_t d=st_get(&it->r); it->st_diff=it->index==it->active?d:it->st_diff+d; it->st=prev_t-it->st_diff;
            }
        }

    it->value=v;
    if(it->r.bad)return it->error=X2_CORRUPT;
    ++it->index;it->data_bits=(it->bytes-3)*8-it->r.remaining;
    out->timestamp=signed_bits(it->time);out->bits=it->value;out->start_timestamp=signed_bits(it->st);*present=1;return X2_OK;
}
x2_status x2_iterator_seek(x2_iterator *it,int64_t timestamp,x2_sample *out,int *present) {
    x2_status s;
    if(!present)return X2_INVALID;
    *present=0;if(!it || !out)return X2_INVALID;
    if(it->error!=X2_OK)return it->error;
    while(!it->index || timestamp>signed_bits(it->time)) {s=x2_iterator_next(it,out,present);if(s!=X2_OK || !*present)return s;}
    out->timestamp=signed_bits(it->time);out->bits=it->value;out->start_timestamp=signed_bits(it->st);*present=1;return X2_OK;
}
void x2_iterator_destroy(x2_iterator *it) {free(it);}
x2_status x2_encoder_resume(x2_encoder *e,const uint8_t *p,size_t bytes) {
    x2_iterator it;x2_status s;x2_sample value;int present;size_t whole,j,tail;
    if(!e)return X2_INVALID;
    s=x2_iterator_reset(&it,p,bytes,e->limit);if(s!=X2_OK)return s;
    do {s=x2_iterator_next(&it,&value,&present);}while(s==X2_OK && present);
    if(s!=X2_OK)return s;
    if(bytes>e->capacity)return X2_LIMIT;
    if(!it.count)return x2_encoder_reset(e);
    /* Complete 64-bit words precede the pending reservoir; padding is discarded. */
    whole=it.data_bits/64;tail=it.data_bits%64;
    x2_encoder_reset(e);memcpy(e->storage,p,bytes);e->w.p=e->storage+3+whole*8;e->w.used=(unsigned)tail;e->w.acc=0;
    for(j=0;j<(tail+7)/8;++j)e->w.acc|=(uint64_t)p[3+whole*8+j]<<(56-8*j);
    if(tail)e->w.acc&=UINT64_MAX<<(64-tail);
    e->count=it.count;e->time=it.time;e->value=it.baseline;e->st=it.st;e->st_diff=it.st_diff;e->active=it.active;e->delta=it.delta;e->lz=it.lz;e->tz=it.tz;return X2_OK;
}
