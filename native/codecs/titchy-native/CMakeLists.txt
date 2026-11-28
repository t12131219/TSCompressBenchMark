add_link_options(-Wl,--no-undefined)
add_compile_options(-ffp-contract=off -fno-fast-math)
add_library(titchy_c SHARED src/common.c src/titchy_c.c src/stream_c.c src/reader.c src/collect.c
            adapter/memory_reader.c adapter/raw_samples.c)
target_include_directories(titchy_c PUBLIC include PRIVATE src)
target_link_libraries(titchy_c PUBLIC m)
