add_library(tscb_gorilla SHARED src/gorilla.c src/stream.c adapter/gorilla_adapter.c)
target_include_directories(tscb_gorilla PUBLIC include PRIVATE ../../adapters/include)
set_target_properties(tscb_gorilla PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED YES POSITION_INDEPENDENT_CODE YES)
install(TARGETS tscb_gorilla LIBRARY DESTINATION runtime/lib)
