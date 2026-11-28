#pragma once
#include <cstdint>
#include <cstddef>
#include <memory>
#include <vector>
namespace sf {
using Bytes=std::vector<uint8_t>;
struct Buffer { const uint8_t *data; size_t size; };
struct Config{int algorithm=0,width=16,ndims=4,path=0;};
// Algorithm IDs: selected Sprintz 0..3.
struct QueryResult {std::vector<int32_t> sum;std::vector<uint32_t> max;};
struct Codec {
 struct Impl;std::unique_ptr<Impl> impl;Config config;
 explicit Codec(Config);Codec(Config,size_t max_input_bytes);~Codec();Codec(const Codec&)=delete;
 void prepare_encode(const uint8_t*,size_t);
 void prepare_decode(const uint8_t*,size_t,size_t);
 // The result borrows the workspace until the next operation or destruction.
 Buffer encode(size_t);
 Buffer decode(size_t,size_t);
 QueryResult query(const uint8_t*,size_t compressed_bytes,size_t raw_bytes);
 size_t workspace_capacity()const;
 size_t message_limit()const;
};
uint32_t crc32(const uint8_t*,size_t);
Bytes frame(Config,const uint8_t*,size_t,const Bytes&);
Bytes unframe(Config,const uint8_t*,size_t,size_t&,uint32_t&);
Bytes unframe(Config,const uint8_t*,size_t,size_t&,uint32_t&,size_t max_input_bytes);
const char*backend();bool supported();
}
