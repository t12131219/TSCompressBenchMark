#include "abba.h"
#include <bzlib.h>
#include <lzma.h>
#include <stdint.h>
#include <string.h>
#include <zlib.h>
#include <zstd.h>

static int zlib_bytes(unsigned codec, int encode, const void *src, size_t n,
                      void *dst, size_t cap, size_t *used) {
    z_stream stream = {0};
    int window = codec==2 ? 31 : 15;
    int rc = encode ? deflateInit2(&stream,9,Z_DEFLATED,window,8,Z_DEFAULT_STRATEGY)
                    : inflateInit2(&stream,window);
    if (rc!=Z_OK) return -1;
    stream.next_in=(Bytef *)src; stream.avail_in=(uInt)n;
    stream.next_out=dst; stream.avail_out=(uInt)cap;
    rc=encode ? deflate(&stream,Z_FINISH) : inflate(&stream,Z_FINISH);
    *used=stream.total_out;
    int ended=encode ? deflateEnd(&stream) : inflateEnd(&stream);
    return rc==Z_STREAM_END && ended==Z_OK && !stream.avail_in ? 0 : -1;
}
int af_qabba_symbol_bytes(unsigned codec, int encode, const void *src, size_t n,
                          void *dst, size_t cap, size_t *used) {
    if (n>UINT32_MAX || cap>UINT32_MAX) return -1;
    if (codec==1 || codec==2) return zlib_bytes(codec,encode,src,n,dst,cap,used);
    if (codec==3) {
        unsigned count=(unsigned)cap;
        int rc=encode ? BZ2_bzBuffToBuffCompress(dst,&count,(char *)src,(unsigned)n,9,0,30)
                      : BZ2_bzBuffToBuffDecompress(dst,&count,(char *)src,(unsigned)n,0,0);
        *used=count; return rc==BZ_OK?0:-1;
    }
    if (codec==4) {
        lzma_stream stream=LZMA_STREAM_INIT;
        lzma_ret rc=encode ? lzma_easy_encoder(&stream,9,LZMA_CHECK_CRC64)
                           : lzma_stream_decoder(&stream,UINT64_MAX,0);
        if (rc!=LZMA_OK) return -1;
        stream.next_in=src; stream.avail_in=n; stream.next_out=dst; stream.avail_out=cap;
        rc=lzma_code(&stream,LZMA_FINISH);
        *used=stream.total_out;
        int success=rc==LZMA_STREAM_END && !stream.avail_in;
        lzma_end(&stream); return success?0:-1;
    }
    if (codec==5) {
        size_t rc=encode ? ZSTD_compress(dst,cap,src,n,19) : ZSTD_decompress(dst,cap,src,n);
        if (ZSTD_isError(rc)) return -1;
        *used=rc; return 0;
    }
    return -1;
}
