#include "mdr_x.hpp"
#include "mgard-x/Metadata/Metadata.hpp"
#include <fstream>
#include <iterator>
#include <memory>
#include <stdexcept>

using namespace mgard_x;
using namespace mgard_x::MDR;

std::vector<Byte> read(const std::string &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) throw std::runtime_error(path);
  return {std::istreambuf_iterator<char>(stream), {}};
}

int main(int argc, char **argv) {
  if (argc != 5) return 1;
  std::string dir = argv[1];
  RefactoredMetadata meta;
  meta.header = read(dir + "/header");
  meta.Deserialize(read(dir + "/metadata"));
  meta.InitializeForReconstruction();
  RefactoredData data;
  data.InitializeForReconstruction(meta);
  for (auto &domain : meta.metadata) {
    domain.requested_tol = std::stod(argv[3]);
    domain.requested_s = std::stod(argv[4]);
  }
  Config cfg;
  cfg.dev_type = device_type::SERIAL;
  cfg.normalize_coordinates = false;
  MDRequest(meta, cfg);
  std::vector<std::unique_ptr<bool[]>> signs;
  std::vector<std::vector<Byte>> components;
  for (size_t d = 0; d < meta.metadata.size(); ++d) {
    const auto &domain = meta.metadata[d];
    for (size_t l = 0; l < domain.level_sizes.size(); ++l) {
      signs.emplace_back(std::make_unique<bool[]>(domain.level_num_elems[l]));
      data.level_signs[d][l] = signs.back().get();
      for (size_t b = 0; b < domain.requested_level_num_bitplanes[l]; ++b) {
        if (!domain.level_sizes[l][b]) continue;
        components.push_back(read(dir + "/component_" + std::to_string(d) + "_" +
                                  std::to_string(l) + "_" + std::to_string(b)));
        if (components.back().size() != domain.level_sizes[l][b]) return 2;
        data.data[d][l][b] = components.back().data();
      }
    }
  }
  ReconstructedData restored;
  MDReconstruct(meta, data, restored, cfg, false);
  MetadataBase header{};
  header.Deserialize(meta.header);
  size_t bytes = header.dtype == data_type::Double ? 8 : 4;
  for (auto n : restored.shape.at(0)) bytes *= n;
  std::ofstream output(argv[2], std::ios::binary);
  output.write(reinterpret_cast<const char *>(restored.data.at(0)), bytes);
  std::free(restored.data.at(0));
  return !output;
}
