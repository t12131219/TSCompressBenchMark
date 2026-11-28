add_link_options(-Wl,--no-undefined)
add_compile_options(-ffp-contract=off -fno-fast-math)
add_library(abba_c SHARED src/common.c src/abba_c.c src/options.c src/codebook.c src/training.c src/abba_elkan.c src/qabba_kmeans.c src/fill.c src/symbol_bytes.c)
target_include_directories(abba_c PUBLIC include PRIVATE src)
target_include_directories(abba_c PRIVATE
    ../lzbench-native/vendor/lzbench/bwt/bzip2
    ../lzbench-native/vendor/lzbench/lz/xz/src/liblzma/api
    ../lzbench-native/vendor/lzbench/lz/zstd/lib)
file(GLOB ZLIB_SOURCES CONFIGURE_DEPENDS vendor/zlib/*.c)
add_library(abba_zlib STATIC ${ZLIB_SOURCES})
target_include_directories(abba_zlib PUBLIC vendor/zlib)
find_package(OpenMP REQUIRED COMPONENTS C)
target_link_libraries(abba_c PUBLIC m PRIVATE abba_zlib lzbench_native OpenMP::OpenMP_C)
