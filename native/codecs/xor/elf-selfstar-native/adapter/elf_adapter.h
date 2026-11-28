#ifndef BASEBENCH_ELF_ADAPTER_H
#define BASEBENCH_ELF_ADAPTER_H
#include <stddef.h>
#include <stdint.h>
int bb_elf_encode(int mode, int dtype, int lifecycle, const void *input, size_t count, size_t block_values,
                  uint8_t *wire, size_t wire_capacity, size_t *wire_size,
                  size_t *bit_lengths, size_t bit_capacity, uint64_t *wall_ns, uint64_t *cpu_ns);
int bb_elf_decode(int mode, int dtype, int lifecycle, const uint8_t *wire, size_t wire_size, size_t count,
                  size_t block_values, const size_t *bit_lengths, size_t bit_count,
                  void *output, size_t output_capacity, uint64_t *wall_ns, uint64_t *cpu_ns);
#endif
