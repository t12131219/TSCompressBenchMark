#ifndef TSCB_ELF_INSTRUMENT_H
#define TSCB_ELF_INSTRUMENT_H
#include "counters.h"

typedef struct {
    bb_xor_counters xor_counts;
    uint64_t erased_values, erased_bits_sum;
} bb_elf_counters;

__attribute__((visibility("hidden"))) void bb_elf_set_instrument(sf_c *, bb_elf_counters *);
__attribute__((visibility("hidden"))) void bb_elf_publish_instrument(bb_elf_counters);
#endif
