find_package(Threads REQUIRED)
include(${CMAKE_CURRENT_SOURCE_DIR}/vendor/sources.cmake)
set(LZBENCH_VENDOR ${CMAKE_CURRENT_SOURCE_DIR}/vendor/lzbench)
set(LZBENCH_INCLUDES
  ${CMAKE_CURRENT_SOURCE_DIR}/include
  ${CMAKE_CURRENT_SOURCE_DIR}/vendor/config
  ${LZBENCH_VENDOR}/lz/zstd/lib/compress
  ${LZBENCH_VENDOR}/lz/brotli/enc
  ${LZBENCH_VENDOR}
  ${LZBENCH_VENDOR}/lz
  ${LZBENCH_VENDOR}/lz/brotli/include
)
foreach(dir src src/common src/liblzma/delta src/liblzma/simple src/liblzma/api src/liblzma/common src/liblzma/lzma src/liblzma/lz src/liblzma/check src/liblzma/rangecoder)
  list(APPEND LZBENCH_INCLUDES ${LZBENCH_VENDOR}/lz/xz/${dir})
endforeach()
add_library(ln_kernels STATIC ${SELECTED_SOURCES})
target_include_directories(ln_kernels PRIVATE ${LZBENCH_INCLUDES})
target_compile_definitions(ln_kernels PRIVATE HAVE_BUILTIN_CTZ=1 ZSTD_MULTITHREAD=1 BROTLI_EXPERIMENTAL=1)
target_link_libraries(ln_kernels PUBLIC Threads::Threads m)
add_library(lzbench_native SHARED src/api.cpp src/extended.cpp src/trace.cpp adapter/lz4_continuation.cpp adapter/extended_adapter.cpp)
target_include_directories(lzbench_native PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include PRIVATE ${LZBENCH_INCLUDES})
target_link_libraries(lzbench_native PUBLIC ln_kernels Threads::Threads m)
set_target_properties(lzbench_native PROPERTIES OUTPUT_NAME basebench_lzbench)
target_link_options(lzbench_native PRIVATE -Wl,--no-undefined)
