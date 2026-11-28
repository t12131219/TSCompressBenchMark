add_library(basebench_chimp SHARED src/chimp.c src/stream.c adapter/chimp_adapter.c)
target_include_directories(basebench_chimp PUBLIC include)
set_target_properties(basebench_chimp PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED YES POSITION_INDEPENDENT_CODE YES)
install(TARGETS basebench_chimp LIBRARY DESTINATION runtime/lib)
