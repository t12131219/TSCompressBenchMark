add_library(tsx_native SHARED src/tsx.c src/common.c)
target_include_directories(tsx_native PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
set_target_properties(tsx_native PROPERTIES OUTPUT_NAME basebench_tsx)
