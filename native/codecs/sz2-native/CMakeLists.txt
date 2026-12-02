find_package(Threads REQUIRED)
include(CheckIncludeFile)
include(CheckSymbolExists)
check_include_file(sys/time.h HAVE_SYS_TIME_H)
check_include_file(unistd.h HAVE_UNISTD_H)
check_symbol_exists(clock_gettime time.h HAVE_CLOCK_GETTIME)
check_symbol_exists(gettimeofday sys/time.h HAVE_GETTIMEOFDAY)
configure_file(upstream/config.h.cmake config.h)

file(GLOB sz2_sources CONFIGURE_DEPENDS upstream/src/*.c)
file(GLOB zlib_sources CONFIGURE_DEPENDS upstream/zlib/*.c)
file(GLOB zstd_sources CONFIGURE_DEPENDS upstream/zstd/common/*.c
     upstream/zstd/compress/*.c upstream/zstd/decompress/*.c)
add_library(basebench_sz2_core STATIC ${sz2_sources} ${zlib_sources} ${zstd_sources})
target_include_directories(basebench_sz2_core PUBLIC upstream/include ${CMAKE_CURRENT_BINARY_DIR}
    PRIVATE upstream/zlib upstream/zstd upstream/zstd/common)
target_compile_definitions(basebench_sz2_core PRIVATE ZSTD_LEGACY_SUPPORT=0)
target_link_libraries(basebench_sz2_core PUBLIC m)

add_library(basebench_sz2 SHARED sz2_native.c)
set_target_properties(basebench_sz2 PROPERTIES C_VISIBILITY_PRESET hidden)
target_link_options(basebench_sz2 PRIVATE -Wl,--exclude-libs,ALL -Wl,--no-undefined)
target_link_libraries(basebench_sz2 PRIVATE basebench_sz2_core Threads::Threads)
