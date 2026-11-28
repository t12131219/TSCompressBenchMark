#pragma once
#include "sf_codec.hpp"
#include "bounds.hpp"
#include <cstring>
#include "query.hpp"

namespace sf {
QueryResult query_simd_delta(Config, const uint8_t*, size_t);
QueryResult query_simd_fire(Config, const uint8_t*, size_t);

template<class U> struct NativeReduction {
    MaxQuery<U> maximum;
    SumQuery<U> total;

    explicit NativeReduction(uint16_t dims) : maximum(dims), total(dims) {}

    void operator()(uint32_t stripe, const __m256i& previous, const __m256i& current, uint32_t repeats=1) {
        maximum(stripe, previous, current, repeats);
        total(stripe, previous, current, repeats);
    }

    QueryResult result(uint16_t dims) {
        std::vector<U> maxima(dims);
        QueryResult output;
        output.sum.resize(dims);
        std::memcpy(maxima.data(), maximum.result().data(), dims * sizeof(U));
        std::memcpy(output.sum.data(), total.result().data(), dims * sizeof(int32_t));
        output.max.assign(maxima.begin(), maxima.end());
        return output;
    }
};
}
