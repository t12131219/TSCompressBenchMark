cmake_minimum_required(VERSION 3.22)
project(basebench_entropy LANGUAGES C CXX ASM)
set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
option(ENTROPY_DYNAMIC_BMI2 "Enable native BMI2 dispatch" ON)
add_compile_options(-ffp-contract=off -fno-fast-math)
add_library(entropy_core STATIC
  vendor/entropy/lib/entropy_common.c vendor/entropy/lib/hist.c vendor/entropy/lib/debug.c
  vendor/entropy/lib/fse_compress.c vendor/entropy/lib/fse_decompress.c vendor/entropy/lib/fseU16.c
  vendor/entropy/lib/huf_compress.c vendor/entropy/lib/huf_decompress.c
  vendor/entropy/programs/zlibh.c)
target_include_directories(entropy_core PUBLIC vendor/entropy/lib vendor/entropy/programs)
target_compile_definitions(entropy_core PRIVATE MEM_FORCE_MEMORY_ACCESS=0 DYNAMIC_BMI2=$<BOOL:${ENTROPY_DYNAMIC_BMI2}>)
add_library(entropy_reference STATIC src/entropy_port.cpp src/entropy_tables.cpp src/zlibh_decode.cpp)
target_include_directories(entropy_reference PUBLIC include PRIVATE src vendor/entropy/lib vendor/entropy/programs)
target_compile_definitions(entropy_reference PRIVATE ENTROPY_REFERENCE=1 ENTROPY_DYNAMIC_BMI2=$<BOOL:${ENTROPY_DYNAMIC_BMI2}>)
target_link_libraries(entropy_reference PUBLIC entropy_core m)
add_library(entropy_adapter SHARED adapter/entropy_adapter.cpp)
target_include_directories(entropy_adapter PRIVATE include)
target_link_libraries(entropy_adapter PRIVATE entropy_reference)
set_target_properties(entropy_adapter PROPERTIES OUTPUT_NAME basebench_entropy)
