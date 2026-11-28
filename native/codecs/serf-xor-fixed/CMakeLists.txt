set(SERF_UPSTREAM "${CMAKE_CURRENT_SOURCE_DIR}/../serf/upstream")
set(SERF_SOURCES
  src/api.cc
  ${SERF_UPSTREAM}/compressor/serf_xor_compressor.cc
  ${SERF_UPSTREAM}/compressor_32/serf_xor_compressor_32.cc
  ${SERF_UPSTREAM}/decompressor/serf_xor_decompressor.cc
  ${SERF_UPSTREAM}/decompressor_32/serf_xor_decompressor_32.cc
  ${SERF_UPSTREAM}/utils/input_bit_stream.cc
  ${SERF_UPSTREAM}/utils/output_bit_stream.cc
  ${SERF_UPSTREAM}/utils/post_office_solver.cc
  ${SERF_UPSTREAM}/utils/post_office_solver_32.cc
  ${SERF_UPSTREAM}/utils/serf_utils_32.cc
  ${SERF_UPSTREAM}/utils/serf_utils_64.cc)
add_library(serf_xor_fixed SHARED ${SERF_SOURCES})
target_include_directories(serf_xor_fixed PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include PRIVATE ${SERF_UPSTREAM})
target_compile_options(serf_xor_fixed PRIVATE -Wall -Wextra)
set_target_properties(serf_xor_fixed PROPERTIES OUTPUT_NAME basebench_serf_xor)
