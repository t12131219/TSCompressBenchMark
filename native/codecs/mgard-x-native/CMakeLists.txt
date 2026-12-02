find_package(OpenMP REQUIRED COMPONENTS CXX)
find_package(ZLIB REQUIRED)

set(MGARD_ENABLE_SERIAL ON)
set(MGARD_ENABLE_OPENMP ON)
set(MGARD_ENABLE_MDR ON)
set(MGARD_VERSION 1.7.0)
foreach(prefix MGARD_VERSION MGARD_FILE_VERSION)
    set(${prefix}_MAJOR 1)
    set(${prefix}_MINOR 7)
    set(${prefix}_PATCH 0)
endforeach()
configure_file(include/MGARDConfig.hpp.in include/MGARDConfig.hpp)
configure_file(include/MGARDXConfig.h.in include/MGARDXConfig.h)
include(MgardXGenerateSource.cmake)
add_subdirectory(src/mgard-x)

add_library(basebench_mgardx SHARED mgardx_native.cpp
    ${MGARD_X_SRC} ${MGARD_X_SERIAL_SRC} ${MGARD_X_OPENMP_SRC})
target_include_directories(basebench_mgardx PRIVATE include "${CMAKE_CURRENT_BINARY_DIR}/include"
    ../sz3-native/upstream/zstd/lib)
target_link_libraries(basebench_mgardx PRIVATE OpenMP::OpenMP_CXX ZLIB::ZLIB sz3_zstd)
target_link_options(basebench_mgardx PRIVATE "LINKER:--no-undefined"
    "LINKER:--version-script,${CMAKE_CURRENT_SOURCE_DIR}/exports.map")
set_target_properties(basebench_mgardx PROPERTIES CXX_VISIBILITY_PRESET hidden VISIBILITY_INLINES_HIDDEN ON)
