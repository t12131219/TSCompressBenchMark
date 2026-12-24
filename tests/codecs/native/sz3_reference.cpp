#include <fstream>
#include <iterator>
#include <vector>
#include "SZ3/api/sz.hpp"

template <class T>
void process(int argc, char** args) {
    std::ifstream input(args[2], std::ios::binary);
    std::vector<char> bytes((std::istreambuf_iterator<char>(input)), {});
    std::ofstream output(args[3], std::ios::binary);
    SZ3::Config config;
    std::vector<size_t> dims;
    for (int i = 6; i < argc; ++i) dims.push_back(std::stoul(args[i]));
    config.setDims(dims.begin(), dims.end());
    if (args[1][0] == 'e') {
        config.errorBoundMode = SZ3::EB_ABS;
        config.absErrorBound = std::stod(args[5]);
        std::vector<T> data(config.num);
        std::memcpy(data.data(), bytes.data(), data.size() * sizeof(T));
        size_t used = 0;
        std::unique_ptr<char[]> payload(SZ_compress(config, data.data(), used));
        output.write(payload.get(), used);
    } else {
        std::unique_ptr<T[]> data(SZ_decompress<T>(config, bytes.data(), bytes.size()));
        output.write(reinterpret_cast<const char*>(data.get()), config.num * sizeof(T));
    }
    if (!output) throw std::runtime_error("cannot write output");
}

int main(int argc, char** argv) {
    if (argc < 7 || argc > 9) return 1;
    switch (std::stoi(argv[4])) {
        case 0: process<float>(argc, argv); break;
        case 1: process<double>(argc, argv); break;
        case 7: process<int32_t>(argc, argv); break;
        default: return 2;
    }
}
