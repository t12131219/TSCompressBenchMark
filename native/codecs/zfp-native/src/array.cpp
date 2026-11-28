#include "zfp_native.h"
#include "zfp/array1.hpp"
#include "zfp/array2.hpp"
#include "zfp/array3.hpp"
#include "zfp/array4.hpp"

#include <cmath>
#include <cstring>
#include <memory>
#include <limits>
#include <new>

struct zn_array {
  const size_t count;

  explicit zn_array(size_t n) : count(n) {}
  virtual ~zn_array() = default;
  virtual const zfp::array& base() const = 0;
  virtual size_t cache_size() const = 0;
  virtual void read(size_t start, size_t count, void* output) const = 0;
  virtual void write(size_t index, const void* value) = 0;
  virtual void flush() = 0;
  virtual void decode(void* output) const = 0;
};

namespace {

template<class Array> struct compressed_array final : zn_array {
  using scalar = typename Array::value_type;
  Array array;

  template<class... Args>
  compressed_array(size_t count, Args... args) : zn_array(count), array(args...) {}

  const zfp::array& base() const override { return array; }
  size_t cache_size() const override { return array.cache_size(); }
  void read(size_t start, size_t count, void* output) const override {
    auto* out = static_cast<scalar*>(output);
    for (size_t i = 0; i < count; ++i) out[i] = array[start + i];
  }
  void write(size_t index, const void* value) override { array[index] = *static_cast<const scalar*>(value); }
  void flush() override { array.flush_cache(); }
  void decode(void* output) const override { array.get(static_cast<scalar*>(output)); }
};

template<class Scalar>
std::unique_ptr<zn_array> make_array(const zn_config& config, size_t count, const void* data, size_t cache) {
  const auto* input = static_cast<const Scalar*>(data);
  const auto* n = config.size;
  const double rate = config.parameter;
  switch (config.dims) {
    case 1: return std::make_unique<compressed_array<zfp::array1<Scalar>>>(count, n[0], rate, input, cache);
    case 2: return std::make_unique<compressed_array<zfp::array2<Scalar>>>(count, n[0], n[1], rate, input, cache);
    case 3: return std::make_unique<compressed_array<zfp::array3<Scalar>>>(count, n[0], n[1], n[2], rate, input, cache);
    case 4: return std::make_unique<compressed_array<zfp::array4<Scalar>>>(count, n[0], n[1], n[2], n[3], rate, input, cache);
    default: return nullptr;
  }
}

} // namespace

zn_status zn_array_create(const zn_config* c, const void* initial, size_t cache, zn_array** out) {
  *out = nullptr;
  if ((c->dims < 1 || c->dims > 4) || c->mode != ZN_RATE ||
      (c->type != ZN_F32 && c->type != ZN_F64) ||
      !std::isfinite(c->parameter) || c->parameter <= 0)
    return ZN_INVALID;
  size_t count = 1;
  for (unsigned i = 0; i < c->dims; ++i) {
    if (!c->size[i] || c->size[i] > std::numeric_limits<size_t>::max() / count) return ZN_INVALID;
    count *= c->size[i];
  }
  try {
    auto a = c->type == ZN_F32 ? make_array<float>(*c, count, initial, cache) : make_array<double>(*c, count, initial, cache);
    *out = a.release();
    return ZN_OK;
  } catch (const std::bad_alloc&) {
    return ZN_NOMEM;
  } catch (const zfp::exception&) {
    return ZN_CODEC;
  }
}

void zn_array_destroy(zn_array* a) { delete a; }
size_t zn_array_compressed_size(const zn_array* a) { return a->base().compressed_size(); }
size_t zn_array_cache_size(const zn_array* a) { return a->cache_size(); }
double zn_array_rate(const zn_array* a) { return a->base().rate(); }
void zn_array_flush(zn_array* a) { a->flush(); }

zn_status zn_array_get_range(const zn_array* a, size_t start, size_t count, void* values) {
  if (start > a->count || count > a->count - start) return ZN_INVALID;
  a->read(start, count, values);
  return ZN_OK;
}

zn_status zn_array_set(zn_array* a, size_t index, const void* value) {
  if (index >= a->count) return ZN_INVALID;
  a->write(index, value);
  return ZN_OK;
}

zn_status zn_array_export(const zn_array* a, void* compressed, size_t bytes) {
  if (bytes != a->base().compressed_size()) return ZN_INVALID;
  std::memcpy(compressed, a->base().compressed_data(), bytes);
  return ZN_OK;
}

zn_status zn_array_import(const zn_config* c, const void* compressed, size_t bytes, zn_array** out) {
  auto rc = zn_array_create(c, nullptr, 0, out);
  if (rc != ZN_OK) return rc;
  auto a = std::unique_ptr<zn_array>(*out);
  *out = nullptr;
  if (bytes != a->base().compressed_size()) return ZN_INVALID;
  std::memcpy(a->base().compressed_data(), compressed, bytes);
  *out = a.release();
  return ZN_OK;
}

zn_status zn_array_decode(const zn_array* a, void* values) {
  a->decode(values);
  return ZN_OK;
}
