add_library(tscb_fpzip_fxrz SHARED src/fpzip_fxrz.c)
target_include_directories(tscb_fpzip_fxrz PUBLIC include)
target_link_libraries(tscb_fpzip_fxrz PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/lib/libfpzip.so.1)
set_target_properties(tscb_fpzip_fxrz PROPERTIES BUILD_RPATH "$ORIGIN" INSTALL_RPATH "$ORIGIN")
add_custom_command(TARGET tscb_fpzip_fxrz POST_BUILD
  COMMAND ${CMAKE_COMMAND} -E copy_if_different ${CMAKE_CURRENT_SOURCE_DIR}/lib/libfpzip.so.1.3.0 $<TARGET_FILE_DIR:tscb_fpzip_fxrz>/libfpzip.so.1.3.0
  COMMAND ${CMAKE_COMMAND} -E create_symlink libfpzip.so.1.3.0 $<TARGET_FILE_DIR:tscb_fpzip_fxrz>/libfpzip.so.1)
