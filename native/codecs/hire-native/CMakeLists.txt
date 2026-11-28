option(HIRE_OPENMP "Enable parallel BWT" ON)
if(HIRE_OPENMP)
 find_package(OpenMP REQUIRED COMPONENTS C)
endif()

set(TRC ${CMAKE_CURRENT_SOURCE_DIR}/vendor/turborc)
set(SAIS ${TRC}/libsais)
string(TIMESTAMP TRC_BUILD_DATE "%Y%m%d")

# TurboRC exports different symbols when anscdf.c and tp.c are built for AVX2.
add_library(hire_turborc_avx OBJECT
 ${TRC}/rccmc_s.c ${TRC}/rccmc_ss.c ${TRC}/anscdf.c
 ${TRC}/tp.c ${TRC}/tp_.c ${TRC}/rcbwt.c)
target_compile_options(hire_turborc_avx PRIVATE -mavx -mpopcnt)
target_include_directories(hire_turborc_avx PRIVATE ${SAIS}/include)
add_library(hire_turborc_avx2 OBJECT
 ${TRC}/bec_b.c ${TRC}/cpu.c ${TRC}/rc_ss.c ${TRC}/rc_s.c
 ${TRC}/rccdf.c ${TRC}/rccmd_s.c ${TRC}/rccmd_ss.c ${TRC}/rcutil.c
 ${TRC}/rcqlfc_s.c ${TRC}/rcqlfc_ss.c ${TRC}/rcqlfc_sf.c
 ${TRC}/anscdf.c ${TRC}/tp.c)
target_compile_options(hire_turborc_avx2 PRIVATE -march=x86-64-v3)
target_compile_definitions(hire_turborc_avx2 PRIVATE BUILD_VERSION="v${TRC_BUILD_DATE}")
add_library(hire_libsais OBJECT ${SAIS}/src/libsais.c ${SAIS}/src/libsais16.c)
target_include_directories(hire_libsais PRIVATE ${SAIS}/include)
target_compile_options(hire_libsais PRIVATE -march=x86-64-v3)
foreach(target IN ITEMS hire_turborc_avx hire_turborc_avx2 hire_libsais)
 target_compile_options(${target} PRIVATE -O3 -fno-strict-aliasing)
endforeach()

add_library(hire_c SHARED src/execution.c src/numeric.c src/container.c src/multivariate.c src/hierarchy.c)
target_include_directories(hire_c PUBLIC include PRIVATE src ${TRC}/include)
target_compile_options(hire_c PRIVATE -ffp-contract=off -fno-fast-math)
target_link_options(hire_c PRIVATE -Wl,--no-undefined)
target_link_libraries(hire_c PRIVATE hire_turborc_avx hire_turborc_avx2 hire_libsais m pthread)

if(HIRE_OPENMP)
 target_compile_definitions(hire_libsais PRIVATE LIBSAIS_OPENMP)
 target_link_libraries(hire_libsais PRIVATE OpenMP::OpenMP_C)
 target_link_libraries(hire_turborc_avx PRIVATE OpenMP::OpenMP_C)
 target_compile_definitions(hire_c PRIVATE HIRE_OPENMP=1)
 target_link_libraries(hire_c PRIVATE OpenMP::OpenMP_C)
 target_link_options(hire_c PRIVATE -Wl,--wrap=GOMP_parallel)
endif()
