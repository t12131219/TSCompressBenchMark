#include "titchy.h"
#include <stdlib.h>
#include <string.h>

struct memory_reader {
    const unsigned char *data;
    size_t size, bytes_read, calls;
    titchy_reader *reader;
};
static int read_at(void *opaque, uint64_t offset, void *out, size_t bytes) {
    struct memory_reader *m = opaque;
    if (offset > m->size || bytes > m->size - offset) return 1;
    memcpy(out, m->data + offset, bytes);
    m->bytes_read += bytes;
    ++m->calls;
    return 0;
}
int bb_titchy_memory_open(const unsigned char *data, size_t size, size_t rows, struct memory_reader **out) {
    struct memory_reader *m = calloc(1, sizeof(*m));
    if (!m) return 1;
    m->data = data; m->size = size;
    int status = titchy_reader_open(read_at, m, size, rows, &m->reader);
    if (status) { free(m); return status; }
    *out = m;
    return 0;
}
void bb_titchy_memory_close(struct memory_reader *m) { titchy_reader_free(m->reader); free(m); }
int bb_titchy_memory_range(struct memory_reader *m, size_t start, size_t count, uint64_t *out) {
    return titchy_reader_range(m->reader, start, count, out, count);
}
int bb_titchy_memory_sample(struct memory_reader *m, size_t index, uint64_t *out) {
    return titchy_reader_sample(m->reader, index, out);
}
int bb_titchy_memory_bit(struct memory_reader *m, size_t index, uint8_t *out) {
    return titchy_reader_bit(m->reader, index, out);
}
void bb_titchy_memory_stats(struct memory_reader *m, size_t *bytes, size_t *calls) {
    *bytes = m->bytes_read; *calls = m->calls;
    m->bytes_read = m->calls = 0;
}
