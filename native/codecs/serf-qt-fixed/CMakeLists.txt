set(SERF_UPSTREAM "${CMAKE_CURRENT_SOURCE_DIR}/../serf/upstream")
set(QT_SOURCES
  src/api.cc ${SERF_UPSTREAM}/compressor/serf_qt_compressor.cc ${SERF_UPSTREAM}/compressor_32/serf_qt_compressor_32.cc
  ${SERF_UPSTREAM}/decompressor/serf_qt_decompressor.cc ${SERF_UPSTREAM}/decompressor_32/serf_qt_decompressor_32.cc
  ${SERF_UPSTREAM}/utils/input_bit_stream.cc ${SERF_UPSTREAM}/utils/output_bit_stream.cc ${SERF_UPSTREAM}/utils/elias_gamma_codec.cc)
add_library(serf_qt_fixed SHARED ${QT_SOURCES})
target_include_directories(serf_qt_fixed PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include PRIVATE ${SERF_UPSTREAM})
set_target_properties(serf_qt_fixed PROPERTIES OUTPUT_NAME basebench_serf_qt)
