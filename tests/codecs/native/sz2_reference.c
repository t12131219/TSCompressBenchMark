#include <stdio.h>
#include <stdlib.h>
#include "sz.h"

int main(int argc, char **argv) {
    if (argc < 7 || argc > 9) return 1;
    int type = atoi(argv[4]);
    double bound = strtod(argv[5], NULL);
    size_t r1 = strtoul(argv[argc - 1], NULL, 10);
    size_t r2 = argc >= 8 ? strtoul(argv[argc - 2], NULL, 10) : 0;
    size_t r3 = argc == 9 ? strtoul(argv[6], NULL, 10) : 0;
    size_t widths[] = {4, 8, 1, 1, 2, 2, 4, 4, 8, 8};
    FILE *input = fopen(argv[2], "rb");
    if (!input || fseek(input, 0, SEEK_END)) return 2;
    size_t size = ftell(input), used = r1 * (r2 ? r2 : 1) * (r3 ? r3 : 1) * widths[type];
    rewind(input);
    void *data = malloc(size);
    if (!data || fread(data, 1, size, input) != size) return 2;
    fclose(input);
    if (SZ_Init(NULL) != SZ_SCES) return 3;
    void *result = argv[1][0] == 'e'
        ? SZ_compress_args(type, data, &used, ABS, bound, 0., 0., 0, 0, r3, r2, r1)
        : SZ_decompress(type, data, size, 0, 0, r3, r2, r1);
    FILE *output = fopen(argv[3], "wb");
    if (!output || !result || fwrite(result, 1, used, output) != used) return 4;
    fclose(output);
    free(data);
    free(result);
    SZ_Finalize();
    return 0;
}
