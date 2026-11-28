add_link_options(-Wl,--no-undefined)
add_compile_options(-ffp-contract=off -fno-fast-math)
include(ExternalProject)
find_program(MAKE_PROGRAM make REQUIRED)
set(NUMERIC ${CMAKE_CURRENT_BINARY_DIR}/numeric)
file(MAKE_DIRECTORY ${NUMERIC}/include)
ExternalProject_Add(gmp_build SOURCE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/vendor/gmp BINARY_DIR ${CMAKE_CURRENT_BINARY_DIR}/gmp
 CONFIGURE_COMMAND ${CMAKE_COMMAND} -E env "CC=${CMAKE_C_COMPILER}" /bin/sh <SOURCE_DIR>/configure --build=x86_64-pc-linux-gnu --prefix=${NUMERIC} --enable-fat --enable-static --disable-shared --with-pic
 BUILD_COMMAND ${MAKE_PROGRAM} -j2 INSTALL_COMMAND ${MAKE_PROGRAM} install BUILD_BYPRODUCTS ${NUMERIC}/lib/libgmp.a)
ExternalProject_Add(mpfr_build SOURCE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/vendor/mpfr BINARY_DIR ${CMAKE_CURRENT_BINARY_DIR}/mpfr DEPENDS gmp_build
 CONFIGURE_COMMAND ${CMAKE_COMMAND} -E env "CC=${CMAKE_C_COMPILER}" /bin/sh <SOURCE_DIR>/configure --prefix=${NUMERIC} --with-gmp=${NUMERIC} --disable-maintainer-mode --enable-static --disable-shared --with-pic
 BUILD_COMMAND ${MAKE_PROGRAM} -j2 INSTALL_COMMAND ${MAKE_PROGRAM} install BUILD_BYPRODUCTS ${NUMERIC}/lib/libmpfr.a)
add_library(plr_c SHARED src/plr_c.c src/codec.c src/numeric.c)
target_include_directories(plr_c PUBLIC include PRIVATE ${NUMERIC}/include)
target_link_libraries(plr_c PUBLIC ${NUMERIC}/lib/libmpfr.a ${NUMERIC}/lib/libgmp.a m)
add_dependencies(plr_c mpfr_build)
