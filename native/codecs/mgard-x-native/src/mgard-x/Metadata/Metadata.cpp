/*
 * Copyright 2026, Oak Ridge National Laboratory.
 * MGARD-X: MultiGrid Adaptive Reduction of Data Portable across GPUs and CPUs
 * Author: Kenneth Moreland (morelandkd@ornl.gov)
 * Date: January 5, 2026
 */

#include "mgard-x/Metadata/Metadata.hpp"
#include "mgard-x/RuntimeX/Utilities/Exceptions.h"

namespace mgard_x {
namespace {
using Bytes = std::vector<Byte>;

// MGARD 1.7 file header fields for uniform CPU grids (src/mgard.proto).
void varint(Bytes &out, uint64_t n) {
  while (n >= 128) { out.push_back(Byte(n) | 128); n >>= 7; }
  out.push_back(Byte(n));
}
void little(Bytes &out, uint64_t n, unsigned width) {
  while (width--) { out.push_back(Byte(n)); n >>= 8; }
}
void integer(Bytes &out, unsigned field, uint64_t n, bool present = false) {
  if (n || present) { varint(out, field * 8); varint(out, n); }
}
void real(Bytes &out, unsigned field, double x) {
  uint64_t bits;
  memcpy(&bits, &x, sizeof(bits));
  if (bits) { varint(out, field * 8 + 1); little(out, bits, 8); }
}
void message(Bytes &out, unsigned field, const Bytes &body) {
  varint(out, field * 8 + 2);
  varint(out, body.size());
  out.insert(out.end(), body.begin(), body.end());
}
Bytes packed(const std::vector<uint64_t> &values) {
  Bytes out;
  for (auto value : values) varint(out, value);
  return out;
}

void require(bool ok) {
  if (!ok) throw InvalidDataException("invalid or unsupported MGARD 1.7 CPU header");
}
struct Reader {
  const Byte *p, *end;
  uint64_t little(unsigned width) {
    require(size_t(end - p) >= width);
    uint64_t n = 0;
    for (unsigned i = 0; i < width; ++i) n |= uint64_t(*p++) << (8 * i);
    return n;
  }
  uint64_t varint() {
    uint64_t n = 0;
    for (unsigned i = 0; i < 64; i += 7) {
      unsigned b = little(1);
      require(i != 63 || b <= 1);
      n |= uint64_t(b & 127) << i;
      if (b < 128) return n;
    }
    throw InvalidDataException("invalid MGARD header integer");
  }
};
struct Fields {
  struct Field { uint64_t value = 0; const Byte *p = nullptr; size_t size = 0; bool present = false; };
  Field fields[13];
  Fields() = default;
  explicit Fields(Reader in) {
    while (in.p != in.end) {
      const auto key = in.varint();
      Field field;
      field.present = true;
      switch (key & 7) {
      case 0: field.value = in.varint(); break;
      case 1: field.value = in.little(8); break;
      case 2:
        field.size = in.varint();
        require(field.size <= size_t(in.end - in.p));
        field.p = in.p;
        in.p += field.size;
        break;
      case 5: in.little(4); break;
      default: require(false);
      }
      if (key / 8 < 13) fields[key / 8] = field;
    }
  }
  uint64_t n(unsigned i) const { return fields[i].value; }
  double x(unsigned i) const {
    double out;
    memcpy(&out, &fields[i].value, sizeof(out));
    return out;
  }
  Fields sub(unsigned i) const {
    const auto &f = fields[i];
    return f.p ? Fields({f.p, f.p + f.size}) : Fields();
  }
  std::vector<uint64_t> list(unsigned i) const {
    std::vector<uint64_t> out;
    const auto &f = fields[i];
    if (f.p) {
      Reader in{f.p, f.p + f.size};
      while (in.p != in.end) out.push_back(in.varint());
    }
    return out;
  }
};

constexpr size_t preamble = 17;
Fields header(const Bytes &wire) {
  require(wire.size() >= preamble && !memcmp(wire.data(), "MGARD", 5));
  Reader in{wire.data() + 5, wire.data() + wire.size()};
  require(in.little(8) == wire.size() - preamble);
  auto crc = in.little(4);
  require(crc == crc32_z(0, in.p, in.end - in.p));
  return Fields(in);
}
} // namespace

std::vector<Byte> MetadataBase::Serialize() {
  require(dstype == data_structure_type::Cartesian_Grid_Uniform &&
          decomposition == decomposition_type::MultiDim);
  Bytes out, body, sub;
  integer(body, 1, 1); integer(body, 2, 7);
  message(out, 2, body); body.clear(); message(out, 3, body);
  integer(sub, 1, total_dims); message(sub, 2, packed(shape));
  message(body, 2, sub); message(out, 4, body); body.clear();
  integer(body, 1, dtype == data_type::Double); integer(body, 2, 1);
  message(out, 5, body); body.clear();
  if (otype == operation_type::Compression) {
    integer(body, 1, ebtype == error_bound_type::REL);
    integer(body, 2, ntype == norm_type::L_2);
    real(body, 3, s);
    if (ebtype == error_bound_type::REL) real(body, 4, norm);
    real(body, 5, tol);
  }
  message(out, 6, body); body.clear();
  if (domain_decomposed) {
    integer(body, 1, 2); message(body, 4, packed(domain_decomposition_block_shape));
  }
  message(out, 7, body); body.clear();
  integer(body, 2, 1); integer(body, 3, l_target);
  if (has_num_global_refactoring_level) integer(body, 5, num_global_refactoring_level, true);
  message(out, 8, body); body.clear();
  if (otype == operation_type::Compression) {
    integer(body, 1, 1); integer(body, 3, sizeof(QUANTIZED_INT) == 8 ? 3 : 2);
  }
  message(out, 9, body); body.clear();
  if (otype == operation_type::MDR) {
    integer(body, 1, 1); integer(body, 2, 2); integer(body, 3, number_bitplanes);
  }
  message(out, 10, body); body.clear();
  if (ltype != lossless_type::Bypass) {
    require(ltype == lossless_type::Huffman || ltype == lossless_type::Huffman_Zstd);
    integer(body, 2, ltype == lossless_type::Huffman ? 3 : 5);
    integer(body, 3, huff_dict_size); integer(body, 4, huff_block_size);
  }
  message(out, 11, body); body.clear();
  integer(body, 1, ptype == processor_type::X_OPENMP ? 2 : 1); message(out, 12, body);
  Bytes wire{'M', 'G', 'A', 'R', 'D'};
  little(wire, out.size(), 8);
  little(wire, crc32_z(0, out.data(), out.size()), 4);
  wire.insert(wire.end(), out.begin(), out.end());
  metadata_size = wire.size();
  return wire;
}

uint64_t MetadataBase::SerializePreambleSize() { return preamble; }
uint64_t MetadataBase::DeserializeSize(Bytes::const_iterator &it) {
  require(!memcmp(&*it, "MGARD", 5));
  it += 5;
  Reader in{&*it, &*it + 8};
  auto n = in.little(8);
  require(n <= UINT32_MAX - preamble);
  it += 8;
  return n + preamble;
}
void MetadataBase::DeserializeVersion(const Bytes &wire) {
  auto h = header(wire);
  auto software = h.sub(2), format = h.sub(3);
  for (unsigned i = 0; i < 3; ++i) {
    software_version[i] = software.n(i + 1);
    file_version[i] = format.n(i + 1);
  }
}
void MetadataBase::Deserialize(const Bytes &wire) {
  auto h = header(wire);
  auto software = h.sub(2), format = h.sub(3);
  require(software.n(1) == 1 && software.n(2) == 7 &&
          (!format.n(1) || (format.n(1) == 1 && format.n(2) == 7)));
  for (unsigned i = 0; i < 3; ++i) {
    software_version[i] = software.n(i + 1);
    file_version[i] = format.n(i + 1);
  }
  metadata_size = wire.size();
  auto domain = h.sub(4), grid = domain.sub(2), dataset = h.sub(5);
  require(!domain.n(1) && !domain.n(3) && dataset.n(1) <= 1 && dataset.n(2) == 1);
  dstype = data_structure_type::Cartesian_Grid_Uniform;
  dtype = dataset.n(1) ? data_type::Double : data_type::Float;
  shape = grid.list(2); total_dims = grid.n(1);
  require(total_dims >= 1 && total_dims <= 2 && shape.size() == total_dims &&
          std::all_of(shape.begin(), shape.end(), [](auto n) { return n > 0; }));
  auto err = h.sub(6);
  ebtype = err.n(1) ? error_bound_type::REL : error_bound_type::ABS;
  ntype = err.n(2) ? norm_type::L_2 : norm_type::L_Inf;
  s = err.x(3); norm = err.x(4); tol = err.x(5);
  auto blocks = h.sub(7), hierarchy = h.sub(8);
  require((blocks.n(1) == 0 || blocks.n(1) == 2) && hierarchy.n(2) == 1);
  domain_decomposed = blocks.n(1) != 0;
  domain_decomposition_block_shape = domain_decomposed ? blocks.list(4) : shape;
  require(domain_decomposition_block_shape.size() == total_dims &&
          std::all_of(domain_decomposition_block_shape.begin(), domain_decomposition_block_shape.end(),
                      [](auto n) { return n > 0; }));
  decomposition = decomposition_type::MultiDim;
  l_target = hierarchy.n(3);
  has_num_global_refactoring_level = hierarchy.fields[5].present;
  num_global_refactoring_level = hierarchy.n(5);
  auto quant = h.sub(9), planes = h.sub(10);
  if (quant.n(1) == 1) {
    require(!planes.n(1) && !quant.n(4) && quant.n(3) == (sizeof(QUANTIZED_INT) == 8 ? 3 : 2));
    otype = operation_type::Compression;
  } else {
    require(!quant.n(1) && planes.n(1) == 1 && planes.n(2) == 2 && !planes.n(4));
    otype = operation_type::MDR;
    number_bitplanes = planes.n(3);
    require(number_bitplanes == 32 || number_bitplanes == 64);
  }
  etype = endiness_type::Little_Endian;
  auto encoding = h.sub(11);
  switch (encoding.n(2)) {
  case 0: require(otype == operation_type::MDR); ltype = lossless_type::Bypass; break;
  case 3: ltype = lossless_type::Huffman; break;
  case 5: ltype = lossless_type::Huffman_Zstd; break;
  default: require(false);
  }
  huff_dict_size = encoding.n(3); huff_block_size = encoding.n(4);
  auto backend = h.sub(12).n(1);
  require(backend == 1 || backend == 2);
  ptype = backend == 1 ? processor_type::X_SERIAL : processor_type::X_OPENMP;
}
void MetadataBase::InitializeConfig(Config &config) {
  config.decomposition = decomposition;
  config.lossless = ltype;
  // Only overwrite a backend's parameters when the metadata actually carries
  // them (non-zero). A file compressed with a non-Huffman backend leaves the
  // Huffman fields at 0; copying those zeros would make
  // HuffmanWorkspace::resize divide by a zero block size. Leaving config
  // defaults intact avoids that (the unused backend's workspace is harmlessly
  // sized with defaults).
  if (huff_dict_size != 0) {
    config.huff_dict_size = huff_dict_size;
  }
  if (huff_block_size != 0) {
    config.huff_block_size = huff_block_size;
  }
  if (block_delta_block_size != 0) {
    config.block_delta_block_size = block_delta_block_size;
  }
  // The decomposition has to be rebuilt with the levels it was made with.
  // Streams from before the level cap was recorded used all levels.
  config.num_global_refactoring_level = has_num_global_refactoring_level
                                            ? (SIZE)num_global_refactoring_level
                                            : std::numeric_limits<SIZE>::max();
  // The hybrid parameters are only meaningful for a hybrid file, and
  // Deserialize refuses to produce a hybrid file without them, so a Hybrid
  // decomposition here always carries a full set. For non-hybrid files leave
  // the caller's Config alone -- those fields are unused and overwriting them
  // with zeros would break a subsequent hybrid compression through the same
  // Config.
  if (decomposition == decomposition_type::Hybrid) {
    config.num_local_refactoring_level = (SIZE)hybrid_num_local_levels;
    config.num_global_refactoring_level = (SIZE)hybrid_num_global_levels;
    config.projection_mode = hybrid_projection_mode;
    config.enable_roi = hybrid_enable_roi;
    if (hybrid_enable_roi) {
      config.roi_tolerance_map = hybrid_roi_tolerance_map;
    }
  }
}

void MetadataBase::PrintSummary() {
  std::cout << "=======Metadata Summary=======\n";
  std::cout << "Signature: ";
  for (const char c : mgard::SIGNATURE)
    std::cout << c;
  std::cout << "\n";
  std::cout << "MGARD version: " << (int)software_version[0] << "."
            << (int)software_version[1] << "." << (int)software_version[2]
            << "\n";
  std::cout << "File format version: " << (int)file_version[0] << "."
            << (int)file_version[1] << "." << (int)file_version[2] << "\n";
  std::cout << "Metadata size: " << metadata_size << "\n";
  std::cout << "Metadata crc32: " << metadata_crc32 << "\n";
  std::cout << "Endiness: ";
  if (etype == endiness_type::Big_Endian) {
    std::cout << "Big Endian\n";
  } else {
    std::cout << "Little Endian\n";
  }
  std::cout << "Data type: ";
  if (dtype == data_type::Float) {
    std::cout << "Float\n";
  } else if (dtype == data_type::Double) {
    std::cout << "Double\n";
  }
  std::cout << "Topology: ";
  if (dstype == data_structure_type::Cartesian_Grid_Uniform) {
    std::cout << "Uniform Grid\n";
  } else if (dstype == data_structure_type::Cartesian_Grid_Non_Uniform) {
    std::cout << "Non-uniform Grid\n";
  }
  std::cout << "Shape: ";
  for (uint64_t &c : shape)
    std::cout << c << " ";
  std::cout << "\n";
  std::cout << "Function Decomposition: ";
  if (decomposition == decomposition_type::MultiDim) {
    std::cout << "MultiDim\n";
  } else if (decomposition == decomposition_type::SingleDim) {
    std::cout << "SingleDim\n";
  } else if (decomposition == decomposition_type::Hybrid) {
    std::cout << "Hybrid\n";
    std::cout << "Local refactoring levels: " << hybrid_num_local_levels
              << "\n";
    std::cout << "Global refactoring levels: " << hybrid_num_global_levels
              << "\n";
    std::cout << "Local block size: " << hybrid_local_block_size << "\n";
    std::cout << "Projection: "
              << (hybrid_projection_mode ==
                          compression_projection_mode_type::Hierarchical
                      ? "hierarchical"
                      : "orthogonal")
              << "\n";
    std::cout << "ROI: ";
    if (hybrid_enable_roi) {
      std::cout << "enabled (" << hybrid_roi_tolerance_map.size()
                << " level-0 blocks";
      if (!hybrid_roi_block_dimensions.empty()) {
        std::cout << ", grid";
        for (uint64_t n : hybrid_roi_block_dimensions)
          std::cout << " " << n;
      }
      std::cout << ")\n";
    } else {
      std::cout << "disabled\n";
    }
  }
  std::cout << "Domain Decomposition: ";
  if (domain_decomposed) {
    std::cout << "blocks of ";
    for (size_t d = 0; d < domain_decomposition_block_shape.size(); d++) {
      std::cout << (d ? "x" : "") << domain_decomposition_block_shape[d];
    }
    std::cout << "\n";
  } else {
    std::cout << "No\n";
  }
  std::cout << "Error bound mode: ";
  if (ebtype == error_bound_type::REL) {
    std::cout << "REL\n";
  } else if (ebtype == error_bound_type::ABS) {
    std::cout << "ABS\n";
  }
  std::cout << "Norm type: ";
  if (ntype == norm_type::L_Inf) {
    std::cout << "L_Inf\n";
  } else if (ntype == norm_type::L_2) {
    std::cout << "L_2\n";
  }
  std::cout << "Norm: " << norm << "\n";
  std::cout << "tol: " << tol << "\n";
  std::cout << "s: " << s << "\n";

  std::cout << "Lossless:  ";
  if (ltype == mgard_x::lossless_type::Huffman) {
    std::cout << "Huffman\n";
    std::cout << "Huffman dictionary size: " << huff_dict_size << "\n";
    std::cout << "Huffman block size: " << huff_block_size << "\n";
  } else if (ltype == mgard_x::lossless_type::Huffman_LZ4) {
    std::cout << "Huffman_LZ4\n";
    std::cout << "Huffman dictionary size: " << huff_dict_size << "\n";
    std::cout << "Huffman block size: " << huff_block_size << "\n";
  } else if (ltype == mgard_x::lossless_type::LZ4) {
    std::cout << "LZ4\n";
  } else if (ltype == mgard_x::lossless_type::Huffman_Zstd) {
    std::cout << "Huffman_Zstd\n";
    std::cout << "Huffman dictionary size: " << huff_dict_size << "\n";
    std::cout << "Huffman block size: " << huff_block_size << "\n";
  } else if (ltype == mgard_x::lossless_type::CPU_Lossless) {
    std::cout << "CPU_Lossless\n";
  } else if (ltype == mgard_x::lossless_type::BlockDelta) {
    std::cout << "BlockDelta\n";
    std::cout << "BlockDelta block size: " << block_delta_block_size << "\n";
  }

  std::cout << "Backend:  ";
  if (ptype == processor_type::X_SERIAL) {
    std::cout << "X_SERIAL\n";
  } else if (ptype == processor_type::X_CUDA) {
    std::cout << "X_OPENMP\n";
  } else if (ptype == processor_type::X_OPENMP) {
    std::cout << "X_CUDA\n";
  } else if (ptype == processor_type::X_HIP) {
    std::cout << "X_HIP\n";
  } else if (ptype == processor_type::X_SYCL) {
    std::cout << "X_SYCL\n";
  }
}

bool MetadataBase::WrittenByV160OrEarlier() const {
  return software_version[0] < 1 ||
         (software_version[0] == 1 && software_version[1] <= 6);
}
} // namespace mgard_x
