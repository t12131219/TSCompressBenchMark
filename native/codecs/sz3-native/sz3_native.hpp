#pragma once

#include <cstddef>
#include <cstdint>

namespace SZ3 { class Config; }

template <class T>
void* encode(const SZ3::Config&, const void*, size_t&);

template <class T>
void* decode(SZ3::Config&, const void*, size_t, size_t, size_t);
