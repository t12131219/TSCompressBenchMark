set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/lzsse/lzsse2/lzsse2.cpp" PROPERTIES COMPILE_OPTIONS "-msse4.1;-fno-strict-aliasing")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/lzsse/lzsse8/lzsse8.cpp" PROPERTIES COMPILE_OPTIONS "-msse4.1;-fno-strict-aliasing")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_encoder_optimum_fast.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_encoder_optimum_normal.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/fastpos_table.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_encoder_presets.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lz/lz_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lz/lz_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lz/lz_encoder_mf.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/common.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/rangecoder/price_table.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_util.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/outqueue.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_flags_common.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/index.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/check/check.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_encoder_mt.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_decoder_mt.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_common.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_flags_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_flags_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_buffer_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/check/crc32_fast.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_header_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/vli_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/vli_size.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_flags_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma2_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/easy_preset.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/easy_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/index_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma2_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_header_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/vli_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_flags_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/index_hash.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_buffer_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/check/crc64_fast.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/check/sha256.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/delta/delta_common.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/delta/delta_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/delta/delta_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/simple_coder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/simple_encoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/simple_decoder.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/x86.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/powerpc.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/ia64.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/arm.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/armthumb.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/arm64.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/sparc.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set_source_files_properties("${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/riscv.c" PROPERTIES COMPILE_DEFINITIONS "HAVE_CHECK_CRC32;HAVE_CHECK_CRC64;HAVE_CHECK_SHA256;MYTHREAD_POSIX;HAVE_CONFIG_H")
set(SELECTED_SOURCES
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/common/constants.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/common/context.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/common/dictionary.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/common/platform.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/common/transform.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/dec/bit_reader.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/dec/decode.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/dec/huffman.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/dec/prefix.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/dec/state.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/dec/static_init.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/backward_references.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/block_splitter.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/brotli_bit_stream.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/encode.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/encoder_dict.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/entropy_encode.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/fast_log.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/histogram.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/command.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/literal_cost.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/memory.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/metablock.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/static_dict.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/static_dict_lut.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/static_init.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/utf8_util.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/compress_fragment.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/compress_fragment_two_pass.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/cluster.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/bit_cost.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/backward_references_hq.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/dictionary_hash.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/common/shared_dictionary.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/brotli/enc/compound_dictionary.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/bwt/bzip2/blocksort.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/bwt/bzip2/huffman.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/bwt/bzip2/crctable.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/bwt/bzip2/randtable.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/bwt/bzip2/compress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/bwt/bzip2/decompress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/bwt/bzip2/bzlib.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/adler32.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/crc32.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/deflate_compress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/deflate_decompress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/gzip_compress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/gzip_decompress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/utils.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/zlib_compress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/zlib_decompress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/x86/cpu_features.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/libdeflate/lib/arm/cpu_features.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/lz4/lib/lz4.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/lz4/lib/lz4hc.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/lz4/lib/lz4frame.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/lz4/lib/xxhash.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/lzsse/lzsse2/lzsse2.cpp"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/lzsse/lzsse8/lzsse8.cpp"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/snappy/snappy-sinksource.cc"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/snappy/snappy-stubs-internal.cc"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/snappy/snappy.cc"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/snappy/snappy-c.cc"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_encoder_optimum_fast.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_encoder_optimum_normal.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/fastpos_table.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma_encoder_presets.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lz/lz_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lz/lz_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lz/lz_encoder_mf.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/common.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/rangecoder/price_table.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_util.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/outqueue.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_flags_common.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/index.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/check/check.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_encoder_mt.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_decoder_mt.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_common.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_flags_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_flags_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_buffer_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/check/crc32_fast.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_header_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/vli_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/vli_size.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_flags_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma2_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/easy_preset.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/easy_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/index_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/lzma/lzma2_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/block_header_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/vli_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/filter_flags_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/index_hash.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/common/stream_buffer_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/check/crc64_fast.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/check/sha256.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/delta/delta_common.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/delta/delta_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/delta/delta_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/simple_coder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/simple_encoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/simple_decoder.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/x86.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/powerpc.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/ia64.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/arm.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/armthumb.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/arm64.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/sparc.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/xz/src/liblzma/simple/riscv.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/common/zstd_common.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/common/fse_decompress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/common/xxhash.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/common/error_private.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/common/entropy_common.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/common/pool.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/common/debug.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/common/threading.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_compress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_compress_literals.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_compress_sequences.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_compress_superblock.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstdmt_compress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_double_fast.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_fast.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_lazy.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_ldm.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_opt.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/zstd_preSplit.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/fse_compress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/huf_compress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/compress/hist.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/decompress/zstd_decompress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/decompress/huf_decompress.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/decompress/zstd_ddict.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/decompress/zstd_decompress_block.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/dictBuilder/cover.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/dictBuilder/divsufsort.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/dictBuilder/fastcover.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/dictBuilder/zdict.c"
 "${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench/lz/zstd/lib/decompress/huf_decompress_amd64.S"
)
