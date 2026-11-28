add_library(apca_c SHARED src/apca.c)
target_compile_options(apca_c PRIVATE -ffp-contract=off -fno-fast-math)
target_link_libraries(apca_c PRIVATE m)
