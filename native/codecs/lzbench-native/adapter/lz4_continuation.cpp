#include "lz/lz4/lib/lz4.h"
#include "lz/lz4/lib/lz4hc.h"

extern "C" void* bb_lz4_continuation_open(const char* dictionary, int length, int hc, int level) {
    if (hc) {
        auto* stream = LZ4_createStreamHC();
        if (stream) {
            LZ4_resetStreamHC_fast(stream, level);
            LZ4_loadDictHC(stream, dictionary, length);
        }
        return stream;
    }
    auto* stream = LZ4_createStream();
    if (stream) {
        LZ4_resetStream_fast(stream);
        LZ4_loadDict(stream, dictionary, length);
    }
    return stream;
}

extern "C" void bb_lz4_continuation_close(void* stream, int hc) {
    if (hc) LZ4_freeStreamHC(static_cast<LZ4_streamHC_t*>(stream));
    else LZ4_freeStream(static_cast<LZ4_stream_t*>(stream));
}

extern "C" int bb_lz4_continuation_save(void* stream, int hc, char* history, int capacity) {
    return hc ? LZ4_saveDictHC(static_cast<LZ4_streamHC_t*>(stream), history, capacity)
              : LZ4_saveDict(static_cast<LZ4_stream_t*>(stream), history, capacity);
}

extern "C" int bb_lz4_continuation_encode(void* stream, int hc, const char* input, int length,
                                           char* output, int capacity, int acceleration) {
    return hc ? LZ4_compress_HC_continue(static_cast<LZ4_streamHC_t*>(stream), input, output, length, capacity)
              : LZ4_compress_fast_continue(static_cast<LZ4_stream_t*>(stream), input, output, length, capacity,
                                           acceleration);
}

extern "C" int bb_lz4_continuation_decode(const char* input, int length, char* output, int capacity,
                                           const char* history, int history_size) {
    return LZ4_decompress_safe_usingDict(input, output, length, capacity, history, history_size);
}
