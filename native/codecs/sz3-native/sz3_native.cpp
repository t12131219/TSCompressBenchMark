#include "sz3_native.hpp"
#include <array>
#include <cmath>
#include <new>
#include "SZ3/utils/Config.hpp"

#define EXPORT extern "C" __attribute__((visibility("default")))

static const size_t widths[] = {4, 8, 1, 1, 2, 2, 4, 4, 8, 8};
static constexpr std::array encoders = {encode<float>, encode<double>, encode<uint8_t>, encode<int8_t>,
    encode<uint16_t>, encode<int16_t>, encode<uint32_t>, encode<int32_t>, encode<uint64_t>, encode<int64_t>};
static constexpr std::array decoders = {decode<float>, decode<double>, decode<uint8_t>, decode<int8_t>,
    decode<uint16_t>, decode<int16_t>, decode<uint32_t>, decode<int32_t>, decode<uint64_t>, decode<int64_t>};

static size_t data_size(int type, size_t rows, size_t cols) {
    if (type < 0 || type >= 10 || !rows || !cols || rows > SIZE_MAX / cols / widths[type])
        return 0;
    return rows * cols * widths[type];
}

EXPORT int sz3_encode(const void* data, size_t size, int type, size_t rows, size_t cols,
                      int mode, double abs, double rel, double special,
                      void** out, size_t* used) {
    using namespace SZ3;
    if (!data || !size || size != data_size(type, rows, cols) || !out || !used ||
        !std::isfinite(abs) || !std::isfinite(rel) || !std::isfinite(special) ||
        mode < 0 || mode > 5 || ((mode == 0 || mode == 2 || mode == 3) && abs <= 0) ||
        ((mode == 1 || mode == 2 || mode == 3) && rel <= 0) || (mode >= 4 && special <= 0))
        return 1;
    *out = nullptr;
    *used = 0;
    try {
        const int modes[] = {EB_ABS, EB_REL, EB_ABS_AND_REL, EB_ABS_OR_REL, EB_PSNR, EB_L2NORM};
        Config config(rows, cols);
        config.errorBoundMode = modes[mode];
        config.absErrorBound = abs;
        config.relErrorBound = rel;
        config.psnrErrorBound = config.l2normErrorBound = special;
        *out = encoders[type](config, data, *used);
        return 0;
    } catch (...) {
        return 1;
    }
}

EXPORT int sz3_decode(const void* payload, size_t size, int type, size_t rows, size_t cols,
                      void** out, size_t* used) {
    const size_t expected = data_size(type, rows, cols);
    if (!payload || !size || !expected || !out || !used)
        return 1;
    *out = nullptr;
    *used = 0;
    try {
        SZ3::Config config;
        *out = decoders[type](config, payload, size, rows, cols);
        if (!*out)
            return 1;
        *used = expected;
        return 0;
    } catch (...) {
        return 1;
    }
}

EXPORT void sz3_free(void* ptr) { ::operator delete[](ptr); }
