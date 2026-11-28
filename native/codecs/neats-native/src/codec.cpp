#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstring>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <memory>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <variant>
#include "NeaTS.hpp"
#include "LeaTS.hpp"
#include "neats/neats.hpp"

namespace neats {
namespace {
using Nonlinear = pfa::neats::compressor<uint32_t,int64_t,double,double,double>;
using Linear = pfa::leats::compressor<uint32_t,int64_t,double,double,double>;
constexpr uint64_t count_limit = UINT32_MAX / 32;
static_assert(std::endian::native == std::endian::little && sizeof(size_t) == 8);

void require(bool condition, const char *message) {
    if (!condition) throw std::invalid_argument(message);
}
struct Bits {
    std::span<const uint8_t> data;
    uint64_t bits;
    uint8_t width;
    uint64_t get(uint64_t i) const {
        const uint64_t pos = i * width;
        uint64_t value = 0;
        for (unsigned b = 0; b < width; ++b)
            value |= uint64_t((data[(pos+b)/8] >> ((pos+b)%8)) & 1) << b;
        return value;
    }
    uint64_t size() const { return bits / width; }
};
// Validate all lengths and EF/bit-vector invariants before SDSL allocates or queries them.
struct Cursor {
    std::span<const uint8_t> bytes;
    size_t pos = 0;
    void skip(uint64_t n) {
        require(n <= bytes.size()-pos, "truncated stream");
        pos += n;
    }
    template<class T> T get() {
        const auto p = pos; skip(sizeof(T)); T v;
        std::memcpy(&v, bytes.data()+p, sizeof(T)); return v;
    }
    Bits vec(uint8_t width) {
        const bool zero_padding_required = width == 1;
        const uint64_t header = get<uint64_t>();
        const uint64_t n = header & ((uint64_t{1}<<56)-1);
        const uint8_t stored_width = header >> 56;
        require(!width || width == stored_width, "invalid fixed bit-vector width");
        width = stored_width;
        require(width >= 1 && width <= 64 && n % width == 0, "invalid bit-vector width");
        require(n <= uint64_t(bytes.size()-pos)*8, "invalid bit-vector length");
        const auto p = pos; skip(((n+63)/64)*8);
        // SDSL bit_compress() shrinks dynamic vectors in place and can retain
        // old values in unused tail bits. EF/select bit vectors must be zero padded.
        for(uint64_t bit=n;zero_padding_required && bit<uint64_t(pos-p)*8;++bit)
            require(((bytes[p+bit/8]>>(bit%8))&1)==0,"nonzero vector padding");
        return {bytes.subspan(p, pos-p), n, width};
    }
    std::vector<uint64_t> ef(bool rank, uint64_t max_n, uint64_t max_u) {
        require(get<uint8_t>() == unsigned(rank), "invalid EF type");
        const auto u = get<uint64_t>(), n = get<uint64_t>();
        const auto lo = get<uint8_t>();
        require(n > 0 && n <= max_n && u > 0 && u <= max_u && lo >= 1 && lo < 63,
                "invalid EF parameters");
        const auto low = vec(0), high = vec(1);
        require(low.width == lo && low.size() == n && high.bits == (u >> lo)+n+1,
                "invalid EF vectors");
        std::vector<uint64_t> values; values.reserve(n);
        for (uint64_t i=0; i<high.bits; ++i) if (high.get(i)) {
            const uint64_t k = values.size();
            require(k < n && i >= k, "invalid EF population");
            const uint64_t value = ((i-k) << lo) | low.get(k);
            require(value < u && (k == 0 || value >= values.back()), "invalid EF order");
            values.push_back(value);
        }
        require(values.size() == n && values.back()+1 == u, "invalid EF universe");
        return values;
    }
    std::vector<double> coefficients(uint64_t n, bool narrow=false) {
        require(n <= (bytes.size()-pos)/(narrow?4:8), "invalid coefficient count");
        std::vector<double> values; values.reserve(n);
        for (uint64_t i=0; i<n; ++i) {
            double v=narrow?double(get<float>()):get<double>(); require(std::isfinite(v), "nonfinite coefficient"); values.push_back(v);
        }
        return values;
    }
    uint64_t core(Algorithm algo, uint64_t max_values,bool narrow=false,bool configured_bpc=false) {
        const auto bpc=get<uint8_t>();
        const auto n=get<uint32_t>(), residual_bits=get<uint32_t>();
        require((configured_bpc||bpc>=2) && bpc<=32 && n>0 && n<=max_values && n<=count_limit,
                "invalid core parameters or output limit");
        const auto starts=ef(true,n,n);
        require(starts[0]==0, "invalid first segment");
        const uint64_t m=starts.size();
        const auto residuals=vec(64);
        require(residuals.bits == ((uint64_t(residual_bits)+63)/64+1)*64, "invalid residual padding");
        const auto offsets=ef(false,m,uint64_t(residual_bits)+1);
        const auto widths=vec(0);
        require(offsets.size()==m && offsets.back()==residual_bits && widths.size()==m,
                "invalid residual index");
        for (uint64_t k=0; k<m; ++k) {
            const uint64_t end=k+1==m ? n : starts[k+1];
            require(end>starts[k] && widths.get(k)<=bpc && widths.get(k)!=1,
                    "invalid segment");
            const uint64_t previous=k?offsets[k-1]:0;
            require(offsets[k]-previous==(end-starts[k])*widths.get(k), "invalid residual offset");
        }
        std::vector<uint64_t> types(m,0), shifts;
        std::vector<double> t0;
        if (algo==Algorithm::NeaTS) {
            auto a=vec(1), b=vec(1), q=vec(1);
            require(a.bits==m && b.bits==m && q.bits==m, "invalid model vector");
            uint64_t nq=0,ns=0;
            for (uint64_t k=0;k<m;++k) {
                types[k]=a.get(k)|(b.get(k)<<1);
                nq+=types[k]==2; ns+=types[k]==3;
                require(q.get(k)==unsigned(types[k]==2), "invalid model rank");
            }
            require(get<uint64_t>()==nq, "invalid quadratic count"); t0=coefficients(nq,narrow);
            require(get<uint64_t>()==ns, "invalid radical count");
            for (uint64_t k=0;k<ns;++k) shifts.push_back(get<uint32_t>());
        }
        require(get<uint64_t>()==m, "invalid coefficient count");
        const auto t1=coefficients(m,narrow), t2=coefficients(m,narrow&&algo==Algorithm::LeaTS);
        uint64_t qi=0, si=0;
        for(uint64_t k=0;k<m;++k) {
            const double len=(k+1==m?n:starts[k+1])-starts[k];
            if(types[k]==0) {
                const double first=std::ceil(t1[k]+t2[k]);
                const double last=std::ceil(t1[k]*len+t2[k]);
                const auto width=widths.get(k);
                const int64_t margin=width ? int64_t{1}<<(width-1) : 0;
                require(static_cast<long double>(std::min(first,last)) - margin >= INT64_MIN &&
                        static_cast<long double>(std::max(first,last)) + margin <= INT64_MAX,
                        "model prediction out of bounds");
                continue;
            }
            double bound=std::abs(t2[k])+std::abs(t1[k])*len;
            if(types[k]==1) {
                const double exp_bound=std::max(t1[k],0.0)*len;
                bound=exp_bound>100 ? INFINITY : std::abs(t2[k])*std::exp(exp_bound);
            } else if(types[k]==2) bound+=std::abs(t0[qi++])*len*len;
            else if(types[k]==3) bound=std::abs(t2[k])+std::abs(t1[k])*std::sqrt(len+shifts[si++]);
            require(bound < double(uint64_t{1}<<60), "model prediction out of bounds");
        }
        return n;
    }
};

}

using Nonlinear32=pfa::neats::compressor<uint32_t,int64_t,double,float,double>;
using Linear32=pfa::leats::compressor<uint32_t,int64_t,double,float,float>;
namespace {
void config_check(Configuration c) {
 require(c.algorithm==Algorithm::NeaTS||c.algorithm==Algorithm::LeaTS,"algorithm");
 require(c.max_bpc<=32,"bpc 0..32");
 require(c.coefficient_bits==32||c.coefficient_bits==64,"coefficient precision 32/64");
 require(!c.model_cost_only||c.algorithm==Algorithm::NeaTS,"model-only DP weight is NeaTS-only");
}
template<class Core> Core make_core(Configuration c){
 if constexpr(std::is_same_v<Core,Nonlinear>||std::is_same_v<Core,Nonlinear32>)return Core(c.max_bpc,c.model_cost_only);
 else return Core(c.max_bpc);
}
template<class Core> std::vector<uint8_t> encode_configured(std::span<const int64_t> values, Configuration c){
 auto n=values.size();std::ostringstream os(std::ios::binary);
 std::array<uint8_t,8> h{'N','T','I','2',uint8_t(c.algorithm),c.coefficient_bits,c.max_bpc,uint8_t((!n?1:0)|(c.model_cost_only?2:0))};
 os.write((const char*)h.data(),h.size());
 if(n){auto core=make_core<Core>(c);core.partitioning(values.begin(),values.end());core.serialize(os);}
 auto str=os.str();return {str.begin(),str.end()};
}
}
std::vector<uint8_t> compress_integers(std::span<const int64_t> values, Configuration c){
 config_check(c);require(values.size()<=count_limit,"count limit");
 if(c.algorithm==Algorithm::NeaTS) {
  for(auto v:values)require(v>=int64_t(c.max_bpc<2?uint64_t{1}:uint64_t{1}<<(c.max_bpc-1)),"native positive integer domain");
  return c.coefficient_bits==32?encode_configured<Nonlinear32>(values,c):encode_configured<Nonlinear>(values,c);
 }
 return c.coefficient_bits==32?encode_configured<Linear32>(values,c):encode_configured<Linear>(values,c);
}
struct Loaded::Impl {
 using Storage=std::variant<std::monostate,std::unique_ptr<Nonlinear>,std::unique_ptr<Nonlinear32>,std::unique_ptr<Linear>,std::unique_ptr<Linear32>>;
 Storage core_storage;Configuration cfg;uint64_t n=0;
 Execution execution{DecodeBackend::Scalar,1,0};
 explicit Impl(std::span<const uint8_t> bytes,uint64_t max_values){
  require(bytes.size()>=8&&!memcmp(bytes.data(),"NTI2",4),"integer frame header");
  cfg={Algorithm(bytes[4]),bytes[6],bytes[5],bool(bytes[7]&2)};
  config_check(cfg);require(bytes[7]<=3,"configured flags");
  if(bytes[7]&1)require(bytes.size()==8,"empty trailing bytes");
  else {Cursor cursor{bytes,8};n=cursor.core(cfg.algorithm,max_values,cfg.coefficient_bits==32,true);require(cursor.pos==bytes.size(),"configured trailing bytes");}
  if(!n)return;
  std::string storage((const char*)bytes.data()+8,bytes.size()-8);std::istringstream is(storage,std::ios::binary);
  if(cfg.algorithm==Algorithm::NeaTS){if(cfg.coefficient_bits==32)load<Nonlinear32>(is);else load<Nonlinear>(is);}
  else {if(cfg.coefficient_bits==32)load<Linear32>(is);else load<Linear>(is);}
 }
 template<class Core> void load(std::istream& is){auto core=std::make_unique<Core>(Core::load(is));core->native_rebind();require(bool(is)&&core->size()==n,"configured core load");core_storage=std::move(core);}
 template<class F> void visit(F function){std::visit([&](auto& ptr){using T=std::decay_t<decltype(ptr)>;if constexpr(!std::is_same_v<T,std::monostate>)function(*ptr);},core_storage);}
 std::vector<int64_t> query(std::span<const uint32_t> indices,bool indexed,uint32_t start,uint32_t end,DecodeBackend backend,bool full){
  const size_t count=full?n:indexed?indices.size():end-start;std::vector<int64_t> result(count,0);
  visit([&](auto& core){using T=std::decay_t<decltype(core)>;
   if(indexed){for(size_t j=0;j<indices.size();++j)result[j]=core[indices[j]];}
   else if(full){if(backend==DecodeBackend::SIMD)core.simd_decompress(result.data());else core.decompress(result.begin(),result.end());}
   else if constexpr(std::is_same_v<T,Nonlinear>||std::is_same_v<T,Nonlinear32>)core.simd_scan(start,end,result.data());
  });execution.native_calls+=(indexed?indices.size():1);return result;
 }
 std::vector<int64_t> run_integer(std::span<const uint32_t> indices,bool indexed,uint32_t start,uint32_t end,DecodeBackend backend,bool full){
  require(backend==DecodeBackend::Scalar||backend==DecodeBackend::SIMD,"decode backend");require(start<=end&&end<=n,"range bounds");for(auto idx:indices)require(idx<n,"index bounds");
  require(full||indexed||(cfg.algorithm==Algorithm::NeaTS&&backend==DecodeBackend::SIMD),"range scan requires NeaTS SIMD");
  execution={backend,uint32_t(backend==DecodeBackend::SIMD?std::experimental::native_simd<int64_t>::size():1),0};
  if(!n||(indexed&&indices.empty())||(!full&&!indexed&&start==end))return {};
  return query(indices,indexed,start,end,backend,full);
 }

};
Loaded::Loaded(std::span<const uint8_t> b,uint64_t max):p(std::make_unique<Impl>(b,max)){}
Loaded::~Loaded()=default;Loaded::Loaded(Loaded&&) noexcept=default;Loaded& Loaded::operator=(Loaded&&) noexcept=default;
uint64_t Loaded::size()const{return p->n;}Configuration Loaded::configuration()const{return p->cfg;}Execution Loaded::last_execution()const{return p->execution;}
std::array<uint64_t,4> Loaded::model_counts() const {std::array<uint64_t,4> counts{};if(p->n)p->visit([&](auto& core){auto v=core.native_model_counts();for(unsigned j=0;j<4;++j)counts[j]+=v[j];});return counts;}
std::vector<int64_t> Loaded::decode_integers(DecodeBackend b){return p->run_integer({},false,0,p->n,b,true);}
std::vector<int64_t> Loaded::access_integers(std::span<const uint32_t> i){return p->run_integer(i,true,0,p->n,DecodeBackend::Scalar,false);}
std::vector<int64_t> Loaded::range_integers(uint32_t a,uint32_t e,DecodeBackend b){return p->run_integer({},false,a,e,b,false);}
}
