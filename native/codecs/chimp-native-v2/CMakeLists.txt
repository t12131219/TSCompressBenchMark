add_library(tscb_chimp SHARED src/chimp.c src/stream.c adapter/chimp_adapter.c)
target_include_directories(tscb_chimp PUBLIC include)
set_target_properties(tscb_chimp PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED YES POSITION_INDEPENDENT_CODE YES)
install(TARGETS tscb_chimp LIBRARY DESTINATION runtime/lib)
