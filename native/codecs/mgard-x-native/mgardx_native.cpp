#include "mgardx_native.h"
#include "compress_x.hpp"
#include "mdr_x.hpp"
#include "mgard-x/Metadata/Metadata.hpp"

#include <cmath>
#include <cstdlib>
#include <memory>
#include <mutex>
#include <omp.h>
#include <stdexcept>

namespace {
using namespace mgard_x;
using namespace mgard_x::MDR;
using Bytes = std::vector<Byte>;
using Buffer = std::unique_ptr<void, decltype(&std::free)>;
std::mutex runtime_mutex;

void require(bool ok) {
  if (!ok) throw std::invalid_argument("invalid MGARD-X input or frame");
}

struct Grid {
  DIM dimension;
  std::vector<SIZE> shape;
  data_type type;
  size_t bytes;
  Grid(int dtype, int ndims, const size_t *dims) {
    require((dtype == 0 || dtype == 1) && ndims >= 1 && ndims <= 3 && dims);
    dimension = static_cast<DIM>(ndims);
    type = dtype ? data_type::Double : data_type::Float;
    bytes = dtype ? sizeof(double) : sizeof(float);
    for (int i = 0; i < ndims; ++i) {
      require(dims[i] >= 3 && dims[i] <= SIZE_MAX / bytes);
      bytes *= dims[i];
      shape.push_back(dims[i]);
    }
  }
  MetadataBase check_header(const Bytes &header, operation_type operation) const {
    MetadataBase meta{};
    meta.Deserialize(header);
    require(meta.shape == shape && meta.dtype == type && meta.otype == operation);
    return meta;
  }
};

struct Threads {
  int previous;
  explicit Threads(int threads) : previous(omp_get_max_threads()) {
    require(threads >= 0);
    if (threads) omp_set_num_threads(threads);
  }
  ~Threads() { omp_set_num_threads(previous); }
};
Config config_for(int threads) {
  Config config;
  config.dev_type = threads ? device_type::OPENMP : device_type::SERIAL;
  return config;
}

struct Reader {
  const Byte *p;
  size_t remaining;
  const Byte *take(size_t n) {
    require(n <= remaining);
    const auto *start = p;
    p += n;
    remaining -= n;
    return start;
  }
  uint64_t number() {
    auto src = take(8);
    uint64_t result = 0;
    for (unsigned i = 0; i < 8; ++i) result |= uint64_t(src[i]) << (8 * i);
    return result;
  }
  double real() {
    uint64_t bits = number();
    double value;
    memcpy(&value, &bits, sizeof(value));
    return value;
  }
  Bytes bytes(size_t n) { auto start = take(n); return Bytes(start, start + n); }
};

Bytes mgard_header(const void *p, size_t n) {
  Reader r{static_cast<const Byte *>(p), n};
  require(!memcmp(r.take(5), "MGARD", 5));
  auto size = r.number();
  r.take(4);
  r.take(size);
  return Bytes(static_cast<const Byte *>(p), r.p);
}

void number(Byte *&p, uint64_t value) {
  for (unsigned i = 0; i < 8; ++i) { *p++ = Byte(value); value >>= 8; }
}
void real(Byte *&p, double value) {
  uint64_t bits;
  memcpy(&bits, &value, sizeof(bits));
  number(p, bits);
}
void append(Byte *&p, const void *src, size_t size) {
  if (size) memcpy(p, src, size);
  p += size;
}

// The three native sections are the upstream header, serialized metadata,
// and bitplane groups in subdomain/level/bitplane order.
constexpr size_t mdr_prefix = 4 + 4 * 8;

struct RefactorOutput : RefactoredData {
  ~RefactorOutput() {
    for (auto &domain : data)
      for (auto &level : domain)
        for (auto ptr : level) std::free(ptr);
  }
};
struct Reconstruction : ReconstructedData {
  ~Reconstruction() { for (auto ptr : data) std::free(ptr); }
};

// Check each serialized metadata record before the upstream deserializer reads it.
void check_records(const Bytes &metadata, size_t planes, size_t values) {
  Reader r{metadata.data(), metadata.size()};
  auto domains = r.number();
  require(domains && domains <= values);
  for (size_t d = 0; d < domains; ++d) {
    auto bytes = r.number();
    Reader record{r.take(bytes), bytes};
    auto levels = record.number();
    require(levels >= 1 && levels <= 4 && record.number() == planes);
    require(record.remaining == levels * (3 + 2 * planes) * 8);
  }
  require(!r.remaining);
}

void check_request(double target, double s) {
  require(target >= 0 && std::isfinite(target) &&
          (std::isfinite(s) || s == std::numeric_limits<double>::infinity()));
}

template <class T>
double absolute_request(const T *input, size_t count, double tol, double s) {
  double peak = 0, squares = 0;
  for (size_t i = 0; i < count; ++i) {
    double v = std::abs(static_cast<double>(input[i]));
    require(std::isfinite(v));
    if (v > peak) {
      double ratio = peak / v;
      squares = squares * ratio * ratio + 1;
      peak = v;
    } else if (peak) {
      double ratio = v / peak;
      squares += ratio * ratio;
    }
  }
  return std::isinf(s) ? tol * peak : peak * (tol * std::sqrt(squares));
}

template <class F> int call(const void *input, void **out, size_t *size, F fn) {
  if (!out || !size) return 1;
  *out = nullptr;
  *size = 0;
  try {
    require(input != nullptr);
    std::lock_guard<std::mutex> lock(runtime_mutex);
    fn();
    return 0;
  } catch (...) {
    std::free(*out);
    *out = nullptr;
    *size = 0;
    return 1;
  }
}
} // namespace

#define EXPORT extern "C" __attribute__((visibility("default")))
EXPORT void mgardx_free(void *p) { std::free(p); }

EXPORT int mgardx_encode(const void *input, int dtype, int ndims, const size_t *dims,
                         double tol, double s, int mode, int threads,
                         void **out, size_t *size) {
  return call(input, out, size, [&] {
    Grid grid(dtype, ndims, dims);
    check_request(tol, s);
    require(tol > 0 && (mode == 0 || mode == 1));
    Threads workers(threads);
    auto status = compress(grid.dimension, grid.type, grid.shape, tol, s,
                           mode ? error_bound_type::REL : error_bound_type::ABS,
                           input, *out, *size, config_for(threads), false);
    require(status == compress_status_type::Success);
  });
}

EXPORT int mgardx_decode(const void *input, size_t input_size, int dtype,
                         int ndims, const size_t *dims, int threads, void **out, size_t *size) {
  return call(input, out, size, [&] {
    Grid grid(dtype, ndims, dims);
    auto header = mgard_header(input, input_size);
    auto meta = grid.check_header(header, operation_type::Compression);
    size_t blocks = 1;
    for (size_t d = 0; d < grid.shape.size(); ++d) {
      const auto length = grid.shape[d], extent = meta.domain_decomposition_block_shape[d];
      const auto count = 1 + (length - 1) / extent;
      const auto tail = length % extent;
      blocks *= count - (count > 1 && tail > 0 && tail < 3);
    }
    Reader body{static_cast<const Byte *>(input) + header.size(), input_size - header.size()};
    for (size_t i = 0; i < blocks; ++i) body.take(body.number());
    require(!body.remaining);
    Threads workers(threads);
    auto status = decompress(input, input_size, *out, config_for(threads), false);
    require(status == compress_status_type::Success);
    *size = grid.bytes;
  });
}

EXPORT int mdrx_encode(const void *input, int dtype, int ndims, const size_t *dims,
                       double tol, double s, int mode, int lossless, void **out, size_t *size) {
  return call(input, out, size, [&] {
    Grid grid(dtype, ndims, dims);
    check_request(tol, s);
    require(tol > 0 && (mode == 0 || mode == 1));
    double target = tol;
    if (mode) {
      target = dtype ? absolute_request(static_cast<const double *>(input), grid.bytes / (dtype ? 8 : 4), tol, s)
                     : absolute_request(static_cast<const float *>(input), grid.bytes / (dtype ? 8 : 4), tol, s);
      check_request(target, s);
    }
    Config config = config_for(0);
    config.normalize_coordinates = false;
    config.total_num_bitplanes = dtype ? 64 : 32;
    const lossless_type choices[] = {lossless_type::Huffman, lossless_type::Huffman_Zstd,
                                    lossless_type::Bypass};
    require(lossless >= 0 && lossless < 3);
    config.lossless = choices[lossless];
    RefactoredMetadata meta;
    RefactorOutput data;
    MDRefactor(grid.dimension, grid.type, grid.shape, input, meta, data, config, false);
    Bytes metadata = meta.Serialize();
    size_t length = mdr_prefix + meta.header.size() + metadata.size();
    for (const auto &domain : meta.metadata)
      for (const auto &level : domain.level_sizes)
        for (auto n : level) length += n;
    Buffer buffer(std::malloc(length), std::free);
    if (!buffer) throw std::bad_alloc();
    auto *p = static_cast<Byte *>(buffer.get());
    append(p, "MDR1", 4);
    real(p, target);
    real(p, s);
    number(p, meta.header.size());
    number(p, metadata.size());
    append(p, meta.header.data(), meta.header.size());
    append(p, metadata.data(), metadata.size());
    for (size_t d = 0; d < meta.metadata.size(); ++d) {
      const auto &levels = meta.metadata[d].level_sizes;
      for (size_t l = 0; l < levels.size(); ++l)
        for (size_t b = 0; b < levels[l].size(); ++b)
          append(p, data.data[d][l][b], levels[l][b]);
    }
    *size = length;
    *out = buffer.release();
  });
}

EXPORT int mdrx_decode(const void *input, size_t input_size, int dtype, int ndims,
                       const size_t *dims, double target, void **out, size_t *size) {
  return call(input, out, size, [&] {
    Grid grid(dtype, ndims, dims);
    Reader r{static_cast<const Byte *>(input), input_size};
    require(!memcmp(r.take(4), "MDR1", 4));
    double saved_target = r.real(), s = r.real();
    if (target == 0) target = saved_target;
    check_request(target, s);
    size_t header_size = r.number(), metadata_size = r.number();
    RefactoredMetadata meta;
    meta.header = r.bytes(header_size);
    auto header = grid.check_header(meta.header, operation_type::MDR);
    auto metadata = r.bytes(metadata_size);
    check_records(metadata, header.number_bitplanes, grid.bytes / (dtype ? 8 : 4));
    meta.Deserialize(std::move(metadata));
    meta.InitializeForReconstruction();
    RefactoredData data;
    data.InitializeForReconstruction(meta);
    std::vector<std::unique_ptr<bool[]>> signs;
    for (size_t d = 0; d < meta.metadata.size(); ++d) {
      auto &domain = meta.metadata[d];
      domain.requested_tol = target;
      domain.requested_s = s;
      for (size_t l = 0; l < domain.level_sizes.size(); ++l) {
        auto count = domain.level_num_elems[l];
        require(count <= grid.bytes / (dtype ? 8 : 4));
        signs.emplace_back(std::make_unique<bool[]>(count));
        data.level_signs[d][l] = signs.back().get();
        for (size_t b = 0; b < domain.level_sizes[l].size(); ++b)
          data.data[d][l][b] = const_cast<Byte *>(r.take(domain.level_sizes[l][b]));
      }
    }
    require(!r.remaining);
    Config config = config_for(0);
    config.normalize_coordinates = false;
    MDRequest(meta, config);
    Reconstruction result;
    MDReconstruct(meta, data, result, config, false);
    require(result.data.size() == 1 && result.shape[0] == grid.shape);
    *size = grid.bytes;
    *out = result.data[0];
    result.data[0] = nullptr;
  });
}
