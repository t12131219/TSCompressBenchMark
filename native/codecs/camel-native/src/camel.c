#include "camel_native.h"

#include <math.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

enum { DECIMAL_MAX_COUNT = 3 };
static const unsigned threshold[] = {5, 25, 125, 625};
static const unsigned m_value_bits[] = {3, 5, 7, 10, 15};
static const int64_t powers[] = {1, 10, 100, 1000, 10000, 100000};

struct writer {
    uint8_t *bytes;
    size_t bit;
};

struct reader {
    const uint8_t *bytes;
    size_t bit, end;
    bool truncated;
};

static void put(struct writer *out, uint64_t value, unsigned width)
{
    while (width) {
        unsigned room = 8 - out->bit % 8;
        unsigned take = width < room ? width : room;
        width -= take;
        unsigned part = (value >> width) & ((1u << take) - 1);
        out->bytes[out->bit / 8] |= part << (room - take);
        out->bit += take;
    }
}

static uint64_t get(struct reader *in, unsigned width)
{
    uint64_t value = 0;
    if (width > in->end - in->bit) {
        in->truncated = true;
        return 0;
    }
    while (width) {
        unsigned room = 8 - in->bit % 8;
        unsigned take = width < room ? width : room;
        unsigned part = in->bytes[in->bit / 8] >> (room - take);
        value = (value << take) | (part & ((1u << take) - 1));
        in->bit += take;
        width -= take;
    }
    return value;
}

static uint64_t bits(double value)
{
    uint64_t word;
    memcpy(&word, &value, sizeof word);
    return word;
}

static double from_bits(uint64_t word)
{
    double value;
    memcpy(&value, &word, sizeof value);
    return value;
}

static bool valid_value(double value)
{
    return isfinite(value) && fabs(value) <= INT32_MAX;
}

/* Math.round for the bounded operands used by Camel. */
static int64_t java_round(double value)
{
    int64_t integral = (int64_t)value;
    double fraction = value - (double)integral;
    return integral + (fraction >= 0.5) - (fraction < -0.5);
}

static unsigned split_decimal(double magnitude, unsigned *decimal)
{
    unsigned digits = 0;
    while (digits < DECIMAL_MAX_COUNT) {
        double scaled = magnitude * (double)powers[digits];
        if (fabs(scaled - (double)java_round(scaled)) <= 0.0000001)
            break;
        ++digits;
    }
    if (digits == 0)
        digits = 1;
    *decimal = java_round(magnitude * (double)powers[digits]) % powers[digits];
    return digits;
}

static void write_integer(struct writer *out, bool positive, int64_t delta)
{
    put(out, positive, 1);
    if (delta >= -1 && delta <= 1) {
        put(out, delta + 1, 2);
    } else {
        unsigned magnitude = delta < 0 ? -delta : delta;
        put(out, 3, 2);
        put(out, delta > 0, 1);
        put(out, magnitude >= 8, 1);
        put(out, magnitude, magnitude < 8 ? 3 : 16);
    }
}

static unsigned decimal_width(unsigned digits, unsigned prefix)
{
    static const unsigned widths[][4] = {{3}, {3, 5}, {1, 3, 5}, {4, 6, 8}};
    return digits >= 3 && prefix == 3 ? m_value_bits[digits - 1] : widths[digits - 1][prefix];
}

static unsigned prefix_width(unsigned digits)
{
    return digits < 3 ? digits - 1 : 2;
}

static void write_decimal(struct writer *out, unsigned decimal, unsigned digits)
{
    unsigned bound = threshold[digits - 1];
    unsigned m = decimal % bound;
    double scale = powers[digits];
    put(out, digits - 1, 2);
    put(out, decimal >= bound, 1);
    if (decimal >= bound) {
        uint64_t xor_bits = bits(decimal / scale + 1.0) ^ bits(m / scale + 1.0);
        put(out, xor_bits >> (52 - digits), digits);
    }
    unsigned prefix = 0;
    unsigned prefix_bits = prefix_width(digits);
    while (prefix + 1 < (1u << prefix_bits) && m >= (1u << decimal_width(digits, prefix)))
        ++prefix;
    put(out, prefix, prefix_bits);
    put(out, m, decimal_width(digits, prefix));
}

static double read_decimal(struct reader *in, double *scale)
{
    unsigned digits = get(in, 2) + 1;
    bool has_xor = get(in, 1);
    uint64_t xor_bits = has_xor ? get(in, digits) << (52 - digits) : 0;
    unsigned prefix = get(in, prefix_width(digits));
    unsigned m = get(in, decimal_width(digits, prefix));
    *scale = powers[digits];
    double decimal = m / *scale;
    if (has_xor)
        decimal = from_bits(bits(decimal + 1.0) ^ xor_bits) - 1.0;
    return (double)java_round(decimal * *scale) / *scale;
}

int camel_encode_f64(const double *values, size_t count, size_t block_size,
                     uint8_t **payload, size_t *payload_size)
{
    if (!payload || !payload_size)
        return CAMEL_INVALID_ARGUMENT;
    *payload = NULL;
    *payload_size = 0;
    if (!block_size || (count && !values) || count > (SIZE_MAX - 7) / 72)
        return CAMEL_INVALID_ARGUMENT;
    if (!count)
        return CAMEL_OK;
    size_t blocks = 1 + (count - 1) / block_size;
    /* 64 initial bits and at most 8 closing bits per block; 36 bits per delta. */
    size_t capacity = (72 * blocks + 36 * (count - blocks) + 7) / 8;
    struct writer out = {calloc(capacity, 1), 0};
    if (!out.bytes)
        return CAMEL_NO_MEMORY;
    int status = CAMEL_OK;
    int64_t stored = 0;
    for (size_t i = 0; i < count; ++i) {
        double value = values[i];
        if (!valid_value(value)) {
            status = CAMEL_VALUE_RANGE;
            break;
        }
        size_t position = i % block_size;
        int64_t integer = (int32_t)value;
        int64_t delta = integer - stored;
        if (position && (delta <= -65536 || delta >= 65536)) {
            status = CAMEL_DELTA_RANGE;
            break;
        }
        unsigned decimal;
        unsigned digits = split_decimal(fabs(value), &decimal);
        if (!position) {
            int64_t magnitude = integer < 0 ? -integer : integer;
            double first = (double)(magnitude * powers[digits] + decimal) / (double)powers[digits];
            if (value < 0)
                first = -first;
            put(&out, bits(first), 64);
            stored = (int32_t)first;
        } else {
            write_integer(&out, !(value < 0), delta);
            write_decimal(&out, decimal, digits);
            stored = integer;
        }
        if (position == block_size - 1 || i == count - 1) {
            put(&out, 0, 1);
            out.bit += (8 - out.bit % 8) % 8;
        }
    }
    if (status != CAMEL_OK) {
        free(out.bytes);
        return status;
    }
    *payload = out.bytes;
    *payload_size = out.bit / 8;
    return CAMEL_OK;
}

int camel_decode_f64(const uint8_t *payload, size_t payload_size,
                     size_t count, size_t block_size, double **values)
{
    if (!values)
        return CAMEL_INVALID_ARGUMENT;
    *values = NULL;
    if (!block_size || (payload_size && !payload) || payload_size > SIZE_MAX / 8 ||
        count > SIZE_MAX / sizeof(double))
        return CAMEL_INVALID_ARGUMENT;
    if (!count)
        return payload_size ? CAMEL_INVALID_PAYLOAD : CAMEL_OK;
    if (count > payload_size)
        return CAMEL_INVALID_PAYLOAD;
    double *out = malloc(count * sizeof *out);
    if (!out)
        return CAMEL_NO_MEMORY;
    struct reader in = {payload, 0, payload_size * 8, false};
    int64_t stored = 0;
    for (size_t i = 0; i < count; ++i) {
        size_t position = i % block_size;
        if (!position) {
            out[i] = from_bits(get(&in, 64));
            if (!valid_value(out[i]))
                goto invalid;
            stored = (int32_t)out[i];
        } else {
            bool positive = get(&in, 1);
            int64_t delta = (int64_t)get(&in, 2) - 1;
            if (delta == 2) {
                bool positive_delta = get(&in, 1);
                unsigned width = get(&in, 1) ? 16 : 3;
                delta = get(&in, width);
                if (!positive_delta)
                    delta = -delta;
            }
            stored += delta;
            if (stored < -INT32_MAX || stored > INT32_MAX)
                goto invalid;
            int64_t magnitude = stored < 0 ? -stored : stored;
            double scale;
            double decimal = read_decimal(&in, &scale);
            double value = (magnitude * scale + decimal * scale) / scale;
            out[i] = stored < 0 || (!stored && !positive) ? -value : value;
        }
        if (position == block_size - 1 || i == count - 1) {
            if (get(&in, 8 - in.bit % 8))
                goto invalid;
        }
        if (in.truncated)
            goto invalid;
    }
    if (in.bit != in.end)
        goto invalid;
    *values = out;
    return CAMEL_OK;

invalid:
    free(out);
    return CAMEL_INVALID_PAYLOAD;
}

void camel_free(void *buffer)
{
    free(buffer);
}
