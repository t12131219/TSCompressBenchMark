add_library(basebench_gorilla SHARED src/gorilla.c src/stream.c adapter/gorilla_adapter.c)
target_include_directories(basebench_gorilla PUBLIC include PRIVATE ../../adapters/include)
set_target_properties(basebench_gorilla PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED YES POSITION_INDEPENDENT_CODE YES)
install(TARGETS basebench_gorilla LIBRARY DESTINATION runtime/lib)
