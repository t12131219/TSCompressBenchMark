/* Standalone value chunks share the value primitives, not the time controls. */
int bb_values_encode(const uint8_t *values, size_t rows, uint8_t *out,
                     size_t capacity, size_t *written) {
    if (rows > 65535 || capacity < 6 + (rows ? (64 + (rows - 1) * 78 + 7) / 8 : 0)) return 1;
    memcpy(out, VALUES_MAGIC, 4);
    out[4] = (uint8_t)(rows >> 8);
    out[5] = (uint8_t)rows;
    writer w = {out + 6, 0, 0};
    uint64_t baseline = 0;
    unsigned lz = 255, tz = 0;
    for (size_t i = 0; i < rows; ++i) {
        uint64_t value;
        memcpy(&value, values + 8 * i, 8);
        if (!i) put(&w, value, 64);
        else VALUE_PUT(&w, value, baseline, &lz, &tz);
        if (KEEP_BASELINE(value)) baseline = value;
    }
    while (w.used) {
        *w.p++ = (uint8_t)(w.acc >> 56);
        w.acc <<= 8;
        w.used = w.used > 8 ? w.used - 8 : 0;
    }
    *written = (size_t)(w.p - out);
    return 0;
}

int bb_values_decode(const uint8_t *frame, size_t size, size_t rows, uint8_t *values) {
    if (size < 6 || memcmp(frame, VALUES_MAGIC, 4) ||
        (((size_t)frame[4] << 8) | frame[5]) != rows || size - 6 > SIZE_MAX / 8) return 1;
    reader r = {frame + 6, size - 6, (size - 6) * 8, 0, 0, 0};
    uint64_t baseline = 0;
    unsigned lz = 255, tz = 0;
    for (size_t i = 0; i < rows; ++i) {
        uint64_t value = i ? VALUE_GET(&r, &baseline, &lz, &tz) : get(&r, 64);
        if (r.bad) return 1;
        if (KEEP_BASELINE(value)) baseline = value;
        memcpy(values + 8 * i, &value, 8);
    }
    return r.remaining >= 8 || get(&r, (unsigned)r.remaining) || r.bad;
}
