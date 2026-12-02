#include <stdio.h>
#include <stdlib.h>
#include "sz.h"

int main(int argc, char **argv) {
    if (argc != 8) return 1;
    int type = atoi(argv[2]);
    size_t rows = strtoul(argv[3], NULL, 10), cols = strtoul(argv[4], NULL, 10);
    size_t r2 = cols == 1 ? 0 : rows, r1 = cols == 1 ? rows : cols;
    double bound = strtod(argv[5], NULL);
    size_t widths[] = {4, 8, 1, 1, 2, 2, 4, 4, 8, 8};
    FILE *input = fopen(argv[6], "rb");
    if (!input || fseek(input, 0, SEEK_END)) return 2;
    size_t size = ftell(input), used = rows * cols * widths[type];
    rewind(input);
    void *data = malloc(size);
    if (!data || fread(data, 1, size, input) != size) return 2;
    fclose(input);
    if (SZ_Init(NULL) != SZ_SCES) return 3;
    void *result = argv[1][0] == 'e'
        ? SZ_compress_args(type, data, &used, ABS, bound, 0., 0., 0, 0, 0, r2, r1)
        : SZ_decompress(type, data, size, 0, 0, 0, r2, r1);
    FILE *output = fopen(argv[7], "wb");
    if (!output || !result || fwrite(result, 1, used, output) != used) return 4;
    fclose(output);
    free(data);
    free(result);
    SZ_Finalize();
    return 0;
}
