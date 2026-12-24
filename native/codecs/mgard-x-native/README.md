# MGARD-X and MDR-X

CPU sources from MGARD 1.7.0, revision `febe4511a3c4501a93178de3a69ba053734d131e`.
The library instantiates the SERIAL and OPENMP kernels for dimensions 1 through 3.
The metadata reader/writer implements the MGARD 1.7 wire fields for uniform CPU
streams and uses ZLIB for the format's header CRC32. Zstd 1.5.6 is linked from
SZ3's static target.

`MGARD` compression frames use the upstream format. An `MDR1` frame starts with
its four-byte identifier, the absolute recovery tolerance and smoothness as
little-endian binary64, and two little-endian uint64 lengths. The lengths cover
the upstream MGARD header and the serialized `RefactoredMetadata`, respectively.
The rest of the frame stores all the bitplane groups, in subdomain, level and
bitplane order, with lengths from the native metadata. `Bypass` stores raw groups
and uses the `NOOP_COMPRESSOR` encoding identifier.

To run the bidirectional upstream comparisons, point `MGARD_REFERENCE_BUILD`
at a separate build of this upstream revision with both CLI targets, and
`MGARD_REFERENCE_SOURCE` at its source directory. The test links a small MDR-X
reader against the independent library to compare the reconstructed arrays.
