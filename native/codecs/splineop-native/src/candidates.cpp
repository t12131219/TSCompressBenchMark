#include "splineop.h"
#include <cmath>
#include <random>

extern "C" int sp_generate_candidate_matrix(const double *centers, size_t rows,
                                             size_t columns, size_t states,
                                             double variance, uint32_t seed, double *out) {
    if (!centers || !out || !rows || !columns || !states || !std::isfinite(variance) || variance < 0)
        return -1;
    std::mt19937 gen(seed);
    double sd = std::sqrt(variance);
    for (size_t row = 0; row < rows; ++row) {
        std::normal_distribution<double> normal(0., sd);
        const double *center = centers + row * columns;
        double *state = out + row * states * columns;
        for (size_t d = 0; d < columns; ++d) {
            if (!std::isfinite(center[d]))
                return -1;
            state[d] = center[d];
        }
        for (size_t j = 1; j < states; ++j)
            for (size_t d = 0; d < columns; ++d) {
                double value = normal(gen) + center[d];
                if (!std::isfinite(value))
                    return -1;
                state[j * columns + d] = value;
            }
    }
    return 0;
}

extern "C" int sp_generate_candidates(const double *centers, size_t rows,
                                      size_t states, double variance, uint32_t seed,
                                      double *out, size_t capacity) {
    if (rows > 65535 || states > 64 || capacity < rows * states)
        return -1;
    return sp_generate_candidate_matrix(centers, rows, 1, states, variance, seed, out);
}
