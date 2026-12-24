#ifdef TSCB_INSTRUMENT
#include "counters.h"
__attribute__((visibility("hidden"))) void bb_entropy_publish_instrument(size_t, size_t, size_t, size_t);
#endif
#include "entropy_port.hpp"
#include <array>
#include <algorithm>
#include <cstring>
#include <stdexcept>
#include <string>
extern "C" {
#define FSE_STATIC_LINKING_ONLY
#define HUF_STATIC_LINKING_ONLY
#include "fse.h"
#include "hist.h"
#include "huf.h"
}
namespace entropy_port {
const char* cpu_backend() {
#if ENTROPY_DYNAMIC_BMI2 && (defined(__x86_64__) || defined(__i386__)) && (defined(__GNUC__) || defined(__clang__))
    return __builtin_cpu_supports("bmi2") ? "runtime-bmi2" : "runtime-portable";
#else
    return "portable";
#endif
}
namespace {
std::size_t checked(std::size_t n, const char* op="entropy") {
    if (FSE_isError(n)) throw std::runtime_error(std::string(op)+": "+FSE_getErrorName(n));
    return n;
}
std::size_t get32(const std::uint8_t* b, std::size_t p) {
    std::size_t n=0; for (unsigned j=0;j<4;++j) n|=std::size_t(b[p+j])<<(8*j); return n;
}
}
struct TableCodec::Impl {
    Algorithm alg;
    unsigned log=0, streams=0;
    Bytes header;
    std::array<bool, 256> symbols{};
    bool uniform_huff = false;
    std::array<unsigned, FSE_CTABLE_SIZE_U32(12,255)> fc{};
    std::array<unsigned, FSE_DTABLE_SIZE_U32(12)> fd{};
    std::array<unsigned, HUF_CTABLE_SIZE_U32(255)> hc{};
    std::array<unsigned, HUF_DTABLE_SIZE(12)> hd{};
    HUF_CElt* hct() { return reinterpret_cast<HUF_CElt*>(hc.data()); }
    const HUF_CElt* hct() const { return reinterpret_cast<const HUF_CElt*>(hc.data()); }
    void load(const Bytes& b) {
        if(b.size()<8 || b.size()>1024 || std::memcmp(b.data(),"ETB1",4) || b[7]!=0 || (b[4]!=1 && b[4]!=2))
            throw std::runtime_error("invalid entropy model");
        alg=Algorithm(b[4]);log=b[5];streams=b[6];
        if(alg==Algorithm::FSE ? streams!=0 : streams!=1 && streams!=4) throw std::runtime_error("invalid entropy streams");
        // A full alphabet at depth eight has no shorter codes than raw bytes.
        if(alg==Algorithm::Huff && log==8 && b.size()==8) {
            uniform_huff=true; symbols.fill(true); header=b; return;
        }
        if(b.size()==8 || log<(alg==Algorithm::FSE ? FSE_MIN_TABLELOG : 1U) || log>12) throw std::runtime_error("invalid entropy model log");
        if(alg==Algorithm::FSE) {
            short norm[256]{};unsigned max=255,actual=0;
            const auto used=checked(FSE_readNCount(norm,&max,&actual,b.data()+8,b.size()-8));
            if(used!=b.size()-8 || actual!=log) throw std::runtime_error("invalid FSE model");
            for(unsigned i=0; i<=max; ++i) symbols[i]=norm[i]!=0;
            checked(FSE_buildCTable(fc.data(),norm,max,log));checked(FSE_buildDTable(fd.data(),norm,max,log));
        } else {
            unsigned max=255,zeros=0;
            const auto used=checked(HUF_readCTable(hct(),&max,b.data()+8,b.size()-8,&zeros),"HUF_readCTable");
            if(used!=b.size()-8) throw std::runtime_error("invalid HUF model length");
            unsigned depth=0;
            for(unsigned i=0; i<=max; ++i) {
                const auto bits=HUF_getNbBits(hct(),i);
                symbols[i]=bits!=0;
                depth=std::max(depth,bits);
            }
            if(depth!=log) throw std::runtime_error("invalid HUF model log");
            hd[0]=12*0x01000001U;
            if(checked(HUF_readDTableX2(hd.data(),b.data()+8,b.size()-8),"HUF_readDTableX2")!=b.size()-8)
                throw std::runtime_error("invalid HUF model length");
        }
        header=b;
    }
};
Bytes train_table(Algorithm alg, const std::uint8_t* training, std::size_t count,
                  unsigned log, unsigned streams, TrainingMeasurement& sample) {
    if ((alg==Algorithm::Huff && streams!=1 && streams!=4) || (alg!=Algorithm::FSE && alg!=Algorithm::Huff)
        || count<2 || count>block_size || log>12)
        throw std::runtime_error("invalid entropy training options");
    unsigned max=255;
    bool uniform_huff=false;
    short norm[256]{};
    HUF_CREATE_STATIC_CTABLE(hct, 255);
    {
        Clock clock{sample.fit};
        std::array<unsigned,256> counts{};
        if(checked(HIST_count(counts.data(),&max,training,count),"HIST_count")==count)
            throw std::runtime_error("entropy table requires at least two distinct symbols");
        if (alg==Algorithm::FSE) {
            log=unsigned(checked(FSE_normalizeCount(norm,log,counts.data(),count,max)));
        } else {
            const auto used=std::count_if(counts.begin(),counts.end(),[](unsigned n){return n!=0;});
            if(log && used>(1U<<log)) throw std::runtime_error("Huff table log cannot cover observed symbols");
            log=unsigned(checked(HUF_buildCTable(hct,counts.data(),max,log),"HUF_buildCTable"));
            uniform_huff=used==256 && log==8;
        }
    }
    Clock clock{sample.serialize};
    Bytes model(1024);
    model[0]='E'; model[1]='T'; model[2]='B'; model[3]='1';
    model[4]=std::uint8_t(alg); model[5]=std::uint8_t(log);
    model[6]=std::uint8_t(alg==Algorithm::Huff?streams:0);
    std::size_t size;
    if (alg==Algorithm::FSE)
        size=checked(FSE_writeNCount(model.data()+8,model.size()-8,norm,max,log));
    else
        size=uniform_huff ? 0 : checked(HUF_writeCTable(model.data()+8,model.size()-8,hct,max,log),"HUF_writeCTable");
    model.resize(size+8);
    sample.capacity=model.capacity();
    return model;
}
TableCodec::TableCodec(const Bytes& model):impl_(new Impl) { impl_->load(model); }
TableCodec::~TableCodec()=default;
const Bytes& TableCodec::model() const { return impl_->header; }
unsigned TableCodec::effective_table_log() const { return impl_->log; }
unsigned TableCodec::huffman_streams() const { return impl_->streams; }
bool TableCodec::accepts(const std::uint8_t* input, std::size_t size) const {
    return !size || std::all_of(input,input+size,[&](std::uint8_t v){return impl_->symbols[v];});
}
Bytes TableCodec::encode_block(const std::uint8_t* input, std::size_t size, FrameMeasurement& sample) const {
    if(size>block_size) throw std::runtime_error("entropy table block too large");
    Bytes b;
    {
        Clock clock{sample.framing};
        b.resize(9+2*block_size+4096);
    }
    std::size_t c=0;
    {
        Clock clock{sample.codec};
        if(size>1 && !impl_->uniform_huff) {
            if(impl_->alg==Algorithm::FSE)
                c=checked(FSE_compress_usingCTable(b.data()+9,b.size()-9,input,size,impl_->fc.data()));
            else c=checked(impl_->streams==1 ? HUF_compress1X_usingCTable(b.data()+9,b.size()-9,input,size,impl_->hct()) : HUF_compress4X_usingCTable(b.data()+9,b.size()-9,input,size,impl_->hct()));
        }
        if(!c || c>=size) { c=size; if(c) std::memcpy(b.data()+9,input,c); }
        else b[0]=1;
    }
    {
        Clock clock{sample.framing};
        for (unsigned j=0; j<4; ++j) {
            b[1+j]=std::uint8_t(size>>(8*j));
            b[5+j]=std::uint8_t(c>>(8*j));
        }
        b.resize(9+c);
    }
    sample.payload_bytes=c;
    sample.capacity=b.capacity();
#ifdef TSCB_INSTRUMENT
    bb_entropy_publish_instrument(size, b.size(), 1, b[0] == 0);
#endif
    return b;
}
Bytes TableCodec::decode_block(const std::uint8_t* b, std::size_t size, FrameMeasurement& sample) const {
    Bytes out;
    std::size_t n,c;
    {
        Clock clock{sample.framing};
        if(size<9 || b[0]>1) throw std::runtime_error("invalid entropy block");
        n=get32(b,1); c=get32(b,5);
        if(n>block_size || (b[0] && impl_->uniform_huff) || c!=size-9 || (b[0] ? !c || c>=n : c!=n)) throw std::runtime_error("invalid entropy block bounds");
        out.resize(n);
    }
    {
        Clock clock{sample.codec};
        if(!b[0]) { if(n)std::memcpy(out.data(),b+9,n); }
        else {
            std::size_t r;
            if(impl_->alg==Algorithm::FSE)r=checked(FSE_decompress_usingDTable(out.data(),n,b+9,c,impl_->fd.data()));
            else { const int bmi2=std::strcmp(cpu_backend(),"runtime-bmi2")==0;
                r=checked(impl_->streams==1 ? HUF_decompress1X_usingDTable_bmi2(out.data(),n,b+9,c,impl_->hd.data(),bmi2) : HUF_decompress4X_usingDTable_bmi2(out.data(),n,b+9,c,impl_->hd.data(),bmi2)); }
            if(r!=n)throw std::runtime_error("entropy table decoded length");
        }
    }
    sample.payload_bytes=c;
    sample.capacity=out.capacity();
    return out;
}
}
