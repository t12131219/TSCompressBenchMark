add_library(fpc_adapter SHARED adapter/fpc_adapter.c)
target_include_directories(fpc_adapter PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_compile_options(fpc_adapter PRIVATE -fwrapv -fno-strict-aliasing)
set_target_properties(fpc_adapter PROPERTIES OUTPUT_NAME basebench_fpc_adapter)
