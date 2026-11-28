/* MIT; APCA binary64 prediction and recovery. */
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
/* APCA reset draws uniform binary64 weights using NumPy RandomState's MT19937. */
#define APCA_MT_WORDS 624
static uint32_t mt_next(uint32_t state[APCA_MT_WORDS], size_t* index)
{
    if (*index == APCA_MT_WORDS) {
        for (size_t i = 0; i < APCA_MT_WORDS; ++i) {
            uint32_t y = (state[i] & UINT32_C(0x80000000)) |
                         (state[(i + 1) % APCA_MT_WORDS] & UINT32_C(0x7fffffff));
            state[i] = state[(i + 397) % APCA_MT_WORDS] ^ (y >> 1) ^
                       ((y & 1) ? UINT32_C(0x9908b0df) : 0);
        }
        *index = 0;
    }
    uint32_t y = state[(*index)++];
    y ^= y >> 11;
    y ^= (y << 7) & UINT32_C(0x9d2c5680);
    y ^= (y << 15) & UINT32_C(0xefc60000);
    return y ^ (y >> 18);
}

typedef struct {
    uint32_t state[APCA_MT_WORDS];
    size_t index;
} apca_rng;

static void seed_rng(apca_rng *rng, uint32_t seed)
{
    rng->index = APCA_MT_WORDS;
    rng->state[0] = seed;
    for (size_t i = 1; i < APCA_MT_WORDS; ++i) {
        uint32_t prev = rng->state[i - 1];
        rng->state[i] = UINT32_C(1812433253) * (prev ^ (prev >> 30)) + (uint32_t)i;
    }
}

static void draw_weights(apca_rng *rng, double *weights, size_t count)
{
    for (size_t i = 0; i < count; ++i) {
        const uint32_t high = mt_next(rng->state, &rng->index) >> 5;
        const uint32_t low = mt_next(rng->state, &rng->index) >> 6;
        weights[i] = ((double)high * 67108864.0 + (double)low) * 0x1p-53;
    }
}

void apca_initial_weights(uint32_t seed, double *weights, size_t count)
{
    apca_rng rng;
    seed_rng(&rng, seed);
    draw_weights(&rng, weights, count);
}

static double clip(double x,double lo,double hi){return x<lo?lo:x>hi?hi:x;}
/* Reproduce the binary64 reduction order of the reference NumPy/MKL
 * AVX2 dot product with portable scalar operations. */
static double prediction_dot(const double *x, const double *w, size_t length)
{
    double sums[4][4] = {{0}};
    size_t offset = 0;
    for (; length - offset >= 32; offset += 32) {
        for (size_t group = 0; group < 4; ++group) {
            for (size_t lane = 0; lane < 4; ++lane) {
                size_t lo = offset + group * 4 + lane, hi = lo + 16;
                double block = group == 0 ? fma(x[lo], w[lo], x[hi] * w[hi])
                                          : fma(x[hi], w[hi], x[lo] * w[lo]);
                sums[group][lane] += block;
            }
        }
    }
    for (size_t count = 16; count >= 4; count /= 2) {
        if (length - offset < count) continue;
        for (size_t i = 0; i < count; ++i) {
            double *sum = &sums[i / 4][i % 4];
            *sum = fma(x[offset + i], w[offset + i], *sum);
        }
        offset += count;
    }
    for (size_t i = 0; i < length - offset; ++i)
        sums[0][i] = fma(x[offset + i], w[offset + i], sums[0][i]);
    double lanes[4];
    for (size_t i = 0; i < 4; ++i)
        lanes[i] = (sums[0][i] + sums[1][i]) + (sums[2][i] + sums[3][i]);
    return (lanes[0] + lanes[1]) + (lanes[2] + lanes[3]);
}

/* The window retains the last width values. Only an instability reset
 * changes the context other than by appending a value. */
int apca_apply(const double *values, size_t rows, double *model, size_t width,
                      double *bias, int *scalar_bias, uint32_t seed, int decode, double *out)
{
    double *context = malloc(width * sizeof(*context));
    if (!context) return 1;
    apca_rng rng;
    seed_rng(&rng, seed);
    /* The entry reset has already supplied the encoder's initial weights.
     * The decoder's entry reset is overwritten by the transmitted model. */
    for (size_t i = 0; i < width; ++i) {
        mt_next(rng.state, &rng.index);
        mt_next(rng.state, &rng.index);
    }
    size_t used = 0;
    for (size_t i = 0; i < rows; ++i) {
        double prediction = used == 0 ? 0 : context[used - 1];
        if (used == width) {
            prediction = prediction_dot(context, model, width) + *bias;
            if (!isfinite(prediction)) {
                draw_weights(&rng, model, width);
                *bias = 0;
                *scalar_bias = 0;
                used = 0;
                prediction = 0;
            }
        }
        double actual = decode ? clip(prediction + values[i], -1e6, 1e6) : values[i];
        out[i] = decode ? actual : actual - prediction;
        if (used == width) {
            memmove(context, context + 1, (width - 1) * sizeof(*context));
            context[width - 1] = actual;
        } else {
            context[used++] = actual;
        }
        if (used < width) continue;
        double error = actual - prediction;
        if (!isfinite(error)) continue;
        double scaled = .001 * error;
        size_t j = 0;
        while (j < width && isfinite(model[j] + scaled * context[j])) ++j;
        if (j != width) {
            draw_weights(&rng, model, width);
            *bias = 0;
            *scalar_bias = 0;
            used = 0;
            continue;
        }
        for (j = 0; j < width; ++j) model[j] = clip(model[j] + scaled * context[j], -10, 10);
        *bias = clip(*bias + scaled, -10, 10);
        *scalar_bias = 1;
    }
    free(context);
    return 0;
}

