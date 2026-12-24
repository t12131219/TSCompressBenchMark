add_library(tscb_xor2 SHARED src/xor2.c src/stream.c adapter/xor2_adapter.c)
target_include_directories(tscb_xor2 PUBLIC include PRIVATE ../../adapters/include)
set_target_properties(tscb_xor2 PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED YES POSITION_INDEPENDENT_CODE YES)
install(TARGETS tscb_xor2 LIBRARY DESTINATION runtime/lib)
