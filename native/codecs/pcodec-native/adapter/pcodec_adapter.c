/* NativeAuto (C11); input dtype is the standalone number type, not a cast. */
#define _POSIX_C_SOURCE 200809L
#include "pcodec.h"
#include "pcodec_native_ext.h"
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef struct { uint64_t wall_ns, cpu_ns; } Timing;
typedef struct { Timing codec, framing; size_t frame_buffer_bytes; } Measurements;

static uint64_t ns(clockid_t clock) {
    struct timespec t;
    if (clock_gettime(clock,&t)) return 0;
    return (uint64_t)t.tv_sec*1000000000u+t.tv_nsec;
}

static Timing sample(void) {
    return (Timing){ns(CLOCK_MONOTONIC), ns(CLOCK_THREAD_CPUTIME_ID)};
}

static Timing difference(Timing end, Timing start) {
    return (Timing){end.wall_ns-start.wall_ns, end.cpu_ns-start.cpu_ns};
}

static void observe(Timing *elapsed, Timing start) {
    Timing duration=difference(sample(),start);
    elapsed->wall_ns+=duration.wall_ns;
    elapsed->cpu_ns+=duration.cpu_ns;
}

enum { PCODEC_CHUNK_VALUES = 1 << 24, PCWR_HEADER = 24, PCWR_PAGE_ENTRY = 8 };

static void put_size(uint8_t *dst, size_t value) {
    uint32_t word=(uint32_t)value;
    memcpy(dst,&word,sizeof(word));
}

static uint32_t get_size(const uint8_t *src) {
    uint32_t word;
    memcpy(&word,src,sizeof(word));
    return word;
}

/* PCWR stores the wrapped header and chunk metadata once. A multi-page
 * frame includes the row count and byte length of each native page. */
static int encode_wrapped(const void *values, size_t rows, int type,
                          const pcn_config *cfg, const size_t *counts, size_t count_n,
                          pcn_buffer *out, Measurements *m) {
    Timing start=sample();
    const size_t page_count=counts ? count_n : 1+(rows-1)/cfg->max_page_n;
    const size_t data_start=PCWR_HEADER+(page_count>1 ? page_count*PCWR_PAGE_ENTRY : 0);
    pcn_buffer *pages=calloc(page_count,sizeof(*pages));
    if (!pages) return PC_NOMEM;
    pcn_encoder *encoder=NULL;
    pcn_buffer meta={0};
    Timing codec_start=sample();
    int rc=pcn_chunk_new(values,rows,type,cfg,counts,count_n,&encoder);
    if (!rc) rc=pcn_chunk_header_meta(encoder,&meta);
    size_t bytes=data_start+meta.size;
    for (size_t j=0;!rc && j<page_count;++j) {
        rc=pcn_chunk_page(encoder,j,pages+j);
        bytes+=pages[j].size;
    }
    pcn_chunk_destroy(encoder);
    observe(&m->codec,codec_start);
    if (!rc) {
        uint8_t *frame=malloc(bytes);
        if (!frame) rc=PC_NOMEM;
        else {
            uint64_t n=rows;
            memcpy(frame,"PCWR",4);
            frame[4]=page_count==1 ? 1 : 2;
            frame[5]=(uint8_t)type;
            memset(frame+6,0,2);
            memcpy(frame+8,&n,8);
            put_size(frame+16,meta.size);
            put_size(frame+20,page_count==1 ? pages[0].size : page_count);
            memcpy(frame+data_start,meta.data,meta.size);
            size_t pos=data_start+meta.size;
            for (size_t j=0;j<page_count;++j) {
                if (page_count>1) {
                    uint8_t *entry=frame+PCWR_HEADER+j*PCWR_PAGE_ENTRY;
                    put_size(entry,counts ? counts[j] : rows/page_count+(j<rows%page_count));
                    put_size(entry+4,pages[j].size);
                }
                if (pages[j].size) memcpy(frame+pos,pages[j].data,pages[j].size);
                pos+=pages[j].size;
            }
            out->data=frame;
            out->size=bytes;
        }
    }
    for (size_t j=0;j<page_count;++j) pcn_buffer_free(pages[j].data,pages[j].size);
    free(pages);
    pcn_buffer_free(meta.data,meta.size);
    m->framing=difference(difference(sample(),start),m->codec);
    m->frame_buffer_bytes=out->size+page_count*sizeof(*pages);
    return rc;
}

static int decode_wrapped(const uint8_t *frame, size_t bytes, int type, size_t rows,
                          void **values, size_t *count, Measurements *m) {
    Timing start=sample();
    if (bytes<PCWR_HEADER || memcmp(frame,"PCWR",4)!=0 || frame[5]!=type ||
        (frame[4]!=1 && frame[4]!=2) || !rows || rows>PCODEC_CHUNK_VALUES) return PC_CORRUPT;
    uint64_t n;
    memcpy(&n,frame+8,8);
    uint32_t meta_size=get_size(frame+16), entry=get_size(frame+20);
    size_t page_count=frame[4]==1 ? 1 : entry;
    if (n!=rows || !page_count || page_count>rows) return PC_CORRUPT;
    size_t directory_size=frame[4]==1 ? 0 : page_count*PCWR_PAGE_ENTRY;
    if (directory_size>bytes-PCWR_HEADER || meta_size>bytes-PCWR_HEADER-directory_size) return PC_CORRUPT;
    const size_t width=pc_type_size(type), meta_at=PCWR_HEADER+directory_size;
    size_t pos=meta_at+meta_size, at=0;
    uint8_t *dst=malloc(rows*width);
    if (!dst) return PC_NOMEM;
    pcn_decoder *decoder=NULL;
    Timing codec_start=sample();
    int rc=pcn_wrapped_open(frame+meta_at,meta_size,type,&decoder);
    observe(&m->codec,codec_start);
    for (size_t j=0;!rc && j<page_count;++j) {
        const uint8_t *desc=frame+PCWR_HEADER+j*PCWR_PAGE_ENTRY;
        size_t page_rows=frame[4]==1 ? rows : get_size(desc);
        size_t page_size=frame[4]==1 ? entry : get_size(desc+4);
        if (!page_rows || page_rows>rows-at || page_size>bytes-pos) {
            rc=PC_CORRUPT;
            break;
        }
        codec_start=sample();
        rc=pcn_wrapped_start_page(decoder,frame+pos,page_size,page_rows,rows);
        observe(&m->codec,codec_start);
        size_t end=at+page_rows;
        int done=0;
        while (!rc && !done) {
            pcn_buffer batch={0};
            size_t got=0;
            codec_start=sample();
            rc=pcn_read(decoder,4096,&batch,&got,&done);
            observe(&m->codec,codec_start);
            if (!rc && got<=end-at && batch.size==got*width) {
                memcpy(dst+at*width,batch.data,batch.size);
                at+=got;
            } else if (!rc) rc=PC_CORRUPT;
            pcn_buffer_free(batch.data,batch.size);
        }
        if (!rc && at!=end) rc=PC_CORRUPT;
        pos+=page_size;
    }
    codec_start=sample();
    pcn_decoder_destroy(decoder);
    observe(&m->codec,codec_start);
    if (!rc && (at!=rows || pos!=bytes)) rc=PC_CORRUPT;
    if (rc) free(dst);
    else { *values=dst; *count=at; }
    m->framing=difference(difference(sample(),start),m->codec);
    m->frame_buffer_bytes=rows*width;
    return rc;
}

int bb_pcodec_encode(const void *values, size_t rows, int type, int route, const pcn_config *cfg, int uniform_type,
                     const size_t *counts, size_t count_n, uint8_t **frame, size_t *bytes, Measurements *m) {
    *frame=NULL; *bytes=0;
    *m=(Measurements){0};
    size_t width=pc_type_size(type);
    if ((!values && rows) || !width || route<0 || route>3 ||
        (counts && (!count_n || count_n>rows)) || (width==1 && !cfg->enable_8_bit) ||
        (route==3 && (!rows || rows>PCODEC_CHUNK_VALUES || uniform_type))) return PC_INVALID;
    int rc;
    if (route==0 && !counts && !uniform_type && cfg->mode==-1 && cfg->delta==-1) {
        pc_config native=pc_default_config();
        native.level=cfg->level;
        native.chunk_n=cfg->max_page_n;
        Timing start=sample();
        rc=pc_compress_native(values,rows,type,&native,frame,bytes);
        observe(&m->codec,start);
        return rc;
    }
    pcn_buffer out={0};
    if (route==3) {
        rc=encode_wrapped(values,rows,type,cfg,counts,count_n,&out,m);
    } else {
        Timing start=sample();
        rc=pcn_compress_pages(values,rows,type,cfg,uniform_type,counts,count_n,&out);
        observe(&m->codec,start);
    }
    if (rc) pcn_buffer_free(out.data, out.size);
    else { *frame=out.data; *bytes=out.size; }
    return rc;
}

int bb_pcodec_decode(const uint8_t *frame, size_t bytes, int type, int route, size_t rows,
                     void **values, size_t *count, Measurements *m) {
    *values=NULL; *count=0;
    *m=(Measurements){0};
    if (route==3) return decode_wrapped(frame,bytes,type,rows,values,count,m);
    Timing start=sample();
    int rc;
    if (route==0) {
        rc=pc_decompress_bounded(frame,bytes,type,rows,values,count);
    } else {
        pcn_buffer decoded={0};
        rc=pcn_decompress(frame,bytes,type,rows,&decoded,count);
        *values=decoded.data;
    }
    observe(&m->codec,start);
    return rc;
}

void bb_pcodec_free(void *ptr) { pc_free(ptr); }
const char *bb_pcodec_error(int code) { return pc_error(code); }
