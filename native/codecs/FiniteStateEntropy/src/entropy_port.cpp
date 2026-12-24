#ifdef TSCB_INSTRUMENT
#include "counters.h"
static BB_INSTRUMENT_TLS struct {
    uint64_t input_bytes, output_bytes, block_count, uncompressed_blocks;
} last_instrument;
BB_INSTRUMENT_GETTER("{" BB_INSTRUMENT_FIELD(input_bytes) "," BB_INSTRUMENT_FIELD(output_bytes) "," BB_INSTRUMENT_FIELD(block_count) "," BB_INSTRUMENT_FIELD(uncompressed_blocks) "}",
    last_instrument.input_bytes, last_instrument.output_bytes, last_instrument.block_count, last_instrument.uncompressed_blocks)
#endif
#ifdef TSCB_INSTRUMENT
__attribute__((visibility("hidden"))) void bb_entropy_publish_instrument(
    size_t input, size_t output, size_t blocks, size_t raw) {
    last_instrument = {input, output, blocks, raw};
}
#endif
#include "entropy_port.hpp"
#include <algorithm>
#include <array>
#include <cstring>
#include <stdexcept>
extern "C" {
#include "fse.h"
#define HUF_STATIC_LINKING_ONLY
#include "huf.h"
#include "zlibh.h"
#include "fseU16.h"
}

namespace entropy_port {
namespace {
constexpr std::array<std::uint32_t, 256> make_crc() {
    std::array<std::uint32_t, 256> a{};
    for (unsigned i = 0; i < 256; ++i) {
        auto v = std::uint32_t(i);
        for (unsigned j = 0; j < 8; ++j) v = (v >> 1) ^ ((v & 1U) ? 0xedb88320U : 0U);
        a[i] = v;
    }
    return a;
}
constexpr auto crc_table = make_crc();
constexpr unsigned huff_single_stream_mode = 3;
bool compressed_block(Algorithm algorithm, unsigned mode) {
    return mode == 2 || (mode == huff_single_stream_mode && algorithm == Algorithm::Huff);
}
void put(Bytes& v, std::uint64_t n, unsigned bytes) {
    for (unsigned i = 0; i < bytes; ++i) { v.push_back(std::uint8_t(n)); n >>= 8; }
}
std::uint64_t get(const std::uint8_t* v, std::size_t size, std::size_t& p, unsigned bytes) {
    if (p > size || bytes > size - p) throw std::runtime_error("truncated frame");
    std::uint64_t n = 0;
    for (unsigned i = 0; i < bytes; ++i) n |= std::uint64_t(v[p++]) << (8 * i);
    return n;
}
}
std::uint32_t crc32(const std::uint8_t* p, std::size_t n) {
    std::uint32_t c = 0xffffffffU;
    for (std::size_t i = 0; i < n; ++i) c = crc_table[(c ^ p[i]) & 255U] ^ (c >> 8);
    return c ^ 0xffffffffU;
}
const char* implementation_id() {
#ifdef ENTROPY_REFERENCE
    return "upstream-original";
#else
    return "upstream-integration-bounded-fix1";
#endif
}
Codec::Codec(Algorithm algorithm) : Codec(algorithm, Options{}) {}
Codec::Codec(Algorithm algorithm, Options options) : algorithm_(algorithm), options_(options), scratch_(2 * block_size + 4096, 0) {
    const bool words = algorithm == Algorithm::FseU16;
    if (options.max_symbol > (words ? FSEU16_MAX_SYMBOL_VALUE : 255U) ||
        options.table_log > (words ? 13U : 12U) ||
        (options.huffman_streams != 4 && (algorithm != Algorithm::Huff || options.huffman_streams != 1)) ||
        (algorithm == Algorithm::Zlibh && (options.max_symbol != 255 || options.table_log)))
        throw std::runtime_error("unsupported entropy options");
    if (unsigned(algorithm) < 1 || unsigned(algorithm) > 4) throw std::runtime_error("unsupported algorithm");
    if (words) symbols_.resize(block_size / sizeof(std::uint16_t));
}
std::size_t Codec::encode_block(const std::uint8_t* src, std::size_t n, unsigned& mode, FrameMeasurement& sample) {
    if (!n || n > block_size || !src) throw std::runtime_error("invalid block size");
    const bool words = algorithm_ == Algorithm::FseU16;
    if (!words && options_.max_symbol && options_.max_symbol < 255 && std::any_of(src, src+n, [&](std::uint8_t x){ return x > options_.max_symbol; }))
        throw std::runtime_error("byte exceeds max_symbol");
    // Conservative capacity also covers zlibh's literal-only worst case. Do
    // not trust its historical n+256 bound for arbitrary input distributions.
    std::fill(scratch_.begin(), scratch_.end(), 0);
    std::size_t c;
    if (words) {
        if (n % 2) throw std::runtime_error("invalid uint16 block length");
        {
            Clock clock{sample.layout};
            std::memcpy(symbols_.data(), src, n);
        }
        sample.layout_bytes += n;
        ++sample.layout_calls;
        c = FSE_compressU16(scratch_.data(), scratch_.size(), symbols_.data(), n/2,
                            options_.max_symbol, options_.table_log);
        if (FSE_isError(c)) throw std::runtime_error(FSE_getErrorName(c));
        if (c == 1 && n > 2) {
            mode = 1; std::memcpy(scratch_.data(), src, 2); return 2;
        }
        if (n == 2) c = 0;
    } else if (algorithm_ == Algorithm::FSE) {
        c = FSE_compress2(scratch_.data(), scratch_.size(), src, n, options_.max_symbol, options_.table_log ? options_.table_log : 11);
        if (FSE_isError(c)) throw std::runtime_error(FSE_getErrorName(c));
    } else if (algorithm_ == Algorithm::Huff) {
        const auto compress = options_.huffman_streams == 1 ? HUF_compress1X : HUF_compress2;
        c = compress(scratch_.data(), scratch_.size(), src, n, options_.max_symbol,
                     options_.table_log ? options_.table_log : HUF_TABLELOG_DEFAULT);
        if (HUF_isError(c)) throw std::runtime_error(HUF_getErrorName(c));
    } else {
        const int result = ZLIBH_compress(reinterpret_cast<char*>(scratch_.data()),
                                         reinterpret_cast<const char*>(src), int(n));
        if (result <= 0 || std::size_t(result) > scratch_.size() - 16) throw std::runtime_error("zlibh encode failed");
        c = std::size_t(result);
    }
    if (algorithm_ != Algorithm::Zlibh && (c == 0 || c >= n)) {
        mode = 0; std::memcpy(scratch_.data(), src, n); return n;
    }
    if (!words && algorithm_ != Algorithm::Zlibh && c == 1) {
        mode = 1; std::memcpy(scratch_.data(), src, c); return c;
    }
    mode = options_.huffman_streams == 1 ? huff_single_stream_mode : 2; return c;
}
void Codec::decode_block(const std::uint8_t* src, std::size_t c, std::uint8_t* dst,
                         std::size_t n, unsigned mode, FrameMeasurement& sample) {
    const bool words = algorithm_ == Algorithm::FseU16;
    if (!n || n > block_size || !c || (algorithm_ != Algorithm::Zlibh && c > n) ||
        (words && n % 2)) throw std::runtime_error("invalid block bounds");
    if (mode == 0) {
        if (c != n) throw std::runtime_error("invalid raw size");
        std::memcpy(dst, src, n); return;
    }
    if (mode == 1) {
        if (c != (words ? 2U : 1U) || algorithm_ == Algorithm::Zlibh) throw std::runtime_error("invalid RLE block");
        if (words) {
            for (std::size_t pos = 0; pos < n; pos += 2) std::memcpy(dst + pos, src, 2);
        } else {
            std::memset(dst, src[0], n);
        }
        return;
    }
    if (!compressed_block(algorithm_, mode) || (algorithm_ != Algorithm::Zlibh && c >= n)) throw std::runtime_error("invalid block mode");
    std::size_t result;
    if (words) {
        result = FSE_decompressU16(symbols_.data(), n/2, src, c);
        if (FSE_isError(result)) throw std::runtime_error(FSE_getErrorName(result));
        if (result != n / 2) throw std::runtime_error("decoded symbol count mismatch");
        {
            Clock clock{sample.layout};
            std::memcpy(dst, symbols_.data(), n);
        }
        sample.layout_bytes += n;
        ++sample.layout_calls;
        return;
    } else if (algorithm_ == Algorithm::FSE) {
        result = FSE_decompress(dst, n, src, c);
        if (FSE_isError(result)) throw std::runtime_error(FSE_getErrorName(result));
    } else if (algorithm_ == Algorithm::Huff) {
        HUF_CREATE_STATIC_DTABLEX2(table, HUF_TABLELOG_MAX);
        unsigned workspace[HUF_DECOMPRESS_WORKSPACE_SIZE_U32];
        const int bmi2=std::strcmp(cpu_backend(),"runtime-bmi2")==0;
        if (mode == huff_single_stream_mode)
            result = HUF_decompress1X_DCtx_wksp(table,dst,n,src,c,workspace,sizeof(workspace));
        else
            result = HUF_decompress4X_hufOnly_wksp_bmi2(table,dst,n,src,c,workspace,sizeof(workspace),bmi2);
        if (HUF_isError(result)) throw std::runtime_error(HUF_getErrorName(result));
    } else {
#ifdef ENTROPY_REFERENCE
        // This historical API has neither length nor capacity. Only verified
        // encoder-produced streams enter the reference worker. Supply actual
        // initialized lookahead storage, which is not serialized payload.
        {
            Clock clock{sample.layout};
            std::memcpy(scratch_.data(), src, c);
            std::fill_n(scratch_.data() + c, 16, std::uint8_t(0));
        }
        sample.layout_bytes += c;
        ++sample.layout_calls;
        result = std::size_t(ZLIBH_decompress(reinterpret_cast<char*>(dst),
                            reinterpret_cast<const char*>(scratch_.data())));
#else
        result = zlibh_decode_checked(src, c, dst, n);
#endif
    }
    if (result != n) throw std::runtime_error("decoded length mismatch");
}
void Codec::encode(const std::uint8_t* input, std::size_t size, Bytes& output, FrameMeasurement& sample) {
    if (size > max_message) throw std::runtime_error("resource limit");
    const auto count = (size + block_size - 1) / block_size;
    {
        Clock clock{sample.framing};
        output.clear();
        output.reserve(24 + count * 13 + size);
        output.insert(output.end(), {'F', 'E', 'C', '1'});
        put(output, unsigned(algorithm_), 1); put(output, 0, 3);
        put(output, block_size, 4); put(output, size, 8);
        put(output, count, 4);
    }
#ifdef TSCB_INSTRUMENT
    size_t raw_blocks = 0;
#endif
    for (std::size_t p = 0; p < size; p += block_size) {
        const auto n = std::min(block_size, size - p);
        unsigned mode;
        std::size_t c;
        {
            Clock clock{sample.codec};
            c = encode_block(input + p, n, mode, sample);
        }
        {
            Clock clock{sample.framing};
            put(output, mode, 1); put(output, n, 4); put(output, c, 4);
            put(output, crc32(input + p, n), 4);
            output.insert(output.end(), scratch_.begin(), scratch_.begin() + std::ptrdiff_t(c));
        }
        sample.payload_bytes += c;
#ifdef TSCB_INSTRUMENT
        raw_blocks += mode == 0;
#endif
    }
#ifdef TSCB_INSTRUMENT
    bb_entropy_publish_instrument(size, output.size(), count, raw_blocks);
#endif
    sample.capacity = output.capacity();
    sample.blocks = count;
}
void Codec::decode(const std::uint8_t* input, std::size_t size, Bytes& output, FrameMeasurement& sample) {
    Clock framing{sample.framing};
    output.clear();
    if (size < 24 || std::memcmp(input, "FEC1", 4)) throw std::runtime_error("invalid magic");
    std::size_t p = 4;
    if (get(input, size, p, 1) != unsigned(algorithm_) || get(input, size, p, 3) != 0 || get(input, size, p, 4) != block_size)
        throw std::runtime_error("unsupported frame configuration");
    const auto total = get(input, size, p, 8), count = get(input, size, p, 4);
    if (total > max_message || count != (total + block_size - 1) / block_size)
        throw std::runtime_error("resource limit/invalid block count");
    // Validate the complete block map before allocating an advertised total.
    // This does not invoke a codec (the historical reference decoder still
    // requires trusted payloads), and does not change any valid FEC1 bytes.
    std::size_t scan = p, remaining = std::size_t(total);
    for (std::uint64_t i = 0; i < count; ++i) {
        const auto mode = unsigned(get(input, size, scan, 1));
        const auto n = std::size_t(get(input, size, scan, 4));
        const auto c = std::size_t(get(input, size, scan, 4));
        const bool zlibh = algorithm_ == Algorithm::Zlibh;
        get(input, size, scan, 4); // CRC is checked after materialization below.
        if (n != std::min(block_size, remaining) || !c || c > size - scan ||
            (zlibh ? mode != 2 || c > scratch_.size() - 16 :
             mode == 0 ? c != n : mode == 1 ? c != (algorithm_ == Algorithm::FseU16 ? 2U : 1U) :
             !compressed_block(algorithm_, mode) || c >= n))
            throw std::runtime_error("invalid/truncated block map");
        scan += c;
        remaining -= n;
    }
    if (scan != size || remaining)
        throw std::runtime_error("trailing/missing bytes");
    output.resize(std::size_t(total));
    std::size_t written = 0;
    for (std::uint64_t i = 0; i < count; ++i) {
        const auto mode = unsigned(get(input, size, p, 1));
        const auto n = std::size_t(get(input, size, p, 4)), c = std::size_t(get(input, size, p, 4));
        const auto checksum = std::uint32_t(get(input, size, p, 4));
        if (n != std::min(block_size, output.size() - written) || c > size - p)
            throw std::runtime_error("invalid/truncated block");
        {
            Clock clock{sample.codec};
            decode_block(input + p, c, output.data() + written, n, mode, sample);
        }
        sample.payload_bytes += c;
        if (crc32(output.data() + written, n) != checksum) throw std::runtime_error("checksum mismatch");
        p += c; written += n;
    }
    if (p != size || written != output.size()) throw std::runtime_error("trailing/missing bytes");
    sample.capacity = output.capacity();
    sample.blocks = count;
}
}
