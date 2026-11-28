#include "lzbench_extended.hpp"
#include <exception>
#include <memory>

using namespace lzbench_native;
namespace {
thread_local std::string error;
template<class F> int call(F f) {
    try { f(); return 0; }
    catch (const std::exception& e) { error = e.what(); return 1; }
}
struct block_buffer { const unsigned char* data; size_t size; bytes* owner; };
}
extern "C" {
const char* bb_lbx_error() { return error.c_str(); }
int bb_lbx_create(int codec, const char* mode, int level, const char* const* keys,
                  const int64_t* values, size_t count, const unsigned char* dict,
                  size_t dict_size, session** out) {
    return call([&] {
        configuration cfg;
        cfg.codec = static_cast<ln_codec>(codec); cfg.mode = mode; cfg.level = level;
        for (size_t i = 0; i < count; ++i) cfg.parameters.emplace(keys[i], values[i]);
        if (dict_size) cfg.dictionary.assign(dict, dict + dict_size);
        *out = new session(std::move(cfg));
    });
}
void bb_lbx_destroy(session* s) { delete s; }
size_t bb_lbx_lz4_dictionary_bytes(session* s) { return s->lz4_dictionary_bytes(); }
void bb_lbx_brotli_dictionary_usage(session* s, int encode, dictionary_usage* out) {
    *out = s->brotli_dictionary_usage(encode != 0);
}
int bb_lbx_reset(session* s, int encode) { return call([&] { s->reset(encode); }); }
int bb_lbx_reset_brotli_fragment(session* s, size_t offset, int final) {
    return call([&] { s->reset_brotli_fragment(offset, final != 0); });
}
int bb_lbx_process(session* s, int encode, const void* input, size_t n,
                   void* output, size_t cap, size_t* consumed, size_t* produced, int* done) {
    return call([&] {
        auto p = s->process(encode, input, n, output, cap, true);
        *consumed = p.consumed; *produced = p.produced; *done = p.finished;
    });
}
int bb_lbx_block(session* s, int encode, const void* input, size_t n,
                 size_t expected, block_buffer* out) {
    return call([&] {
        auto owned = std::make_unique<bytes>(encode ? s->compress_block(input, n) :
                                                    s->decompress_block(input, n, expected));
        *out = {owned->data(), owned->size(), owned.get()};
        owned.release();
    });
}
void bb_lbx_block_free(bytes* owner) { delete owner; }
void bb_lbx_reset_stats() { reset_worker_stats(); }
void bb_lbx_stats(worker_stats* out) { *out = get_worker_stats(); }
int bb_lbx_train(const unsigned char* data, size_t size, size_t sample_bytes, size_t capacity,
                 block_buffer* out, training_measurement* sample) {
    return call([&] {
        auto owned = std::make_unique<bytes>(train_zstd_dictionary(data, size, sample_bytes, capacity, *sample));
        *out = {owned->data(), owned->size(), owned.get()};
        owned.release();
    });
}
}
