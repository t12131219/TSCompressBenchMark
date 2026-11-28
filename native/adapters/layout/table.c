#include <stddef.h>
#include <stdint.h>
#include <string.h>

void bb_transpose(const void *source, void *target, size_t rows,
                  size_t columns, size_t width) {
    const unsigned char *input = source;
    unsigned char *output = target;
    for (size_t row = 0; row < rows; ++row) {
        for (size_t col = 0; col < columns; ++col) {
            memcpy(output + (col * rows + row) * width,
                   input + (row * columns + col) * width, width);
        }
    }
}

void bb_piecewise_coordinates(const int64_t *timestamps, size_t rows, double *x, int64_t origin) {
    for (size_t i = 0; i < rows; ++i) {
        x[i] = timestamps ? (double)(timestamps[i] / 1000 - origin) : (double)(i + 1) / (double)rows;
    }
}

void bb_piecewise_timestamps(const double *x, size_t rows, int64_t *timestamps, int64_t origin) {
    for (size_t i = 0; i < rows; ++i) {
        timestamps[i] = ((int64_t)x[i] + origin) * 1000;
    }
}
