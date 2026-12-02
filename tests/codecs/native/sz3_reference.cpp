#include <fstream>
#include <iterator>
#include <vector>
#include "SZ3/api/sz.hpp"

template <class T>
void process(char** args) {
    std::ifstream input(args[6], std::ios::binary);
    std::vector<char> bytes((std::istreambuf_iterator<char>(input)), {});
    std::ofstream output(args[7], std::ios::binary);
    SZ3::Config config(std::stoul(args[3]), std::stoul(args[4]));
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
    if (argc != 8) return 1;
    switch (std::stoi(argv[2])) {
        case 0: process<float>(argv); break;
        case 1: process<double>(argv); break;
        case 7: process<int32_t>(argv); break;
        default: return 2;
    }
}
