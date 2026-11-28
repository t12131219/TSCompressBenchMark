#include "entropy_port.hpp"
#include <new>
#include <stdexcept>
using entropy_port::Algorithm;
using entropy_port::Bytes;
extern "C" {
struct bb_entropy_frame { const unsigned char* data; size_t size; Bytes* owner; };
int bb_entropy_frame_apply(int algorithm, int encode, unsigned max_symbol, unsigned table_log, unsigned streams,
                           const unsigned char* input, size_t n, bb_entropy_frame* out,
                           entropy_port::FrameMeasurement* sample) {
  if (!input || !n || (encode && n > entropy_port::max_message)) return 1;
  try {
    auto codec = [&] {
      entropy_port::Clock clock{sample->initialize};
      return entropy_port::Codec(static_cast<Algorithm>(algorithm), {max_symbol, table_log, streams});
    }();
    auto result = std::make_unique<Bytes>();
    if (encode) codec.encode(input, n, *result, *sample);
    else {
      codec.decode(input, n, *result, *sample);
      sample->framing.wall -= sample->codec.wall;
      sample->framing.cpu -= sample->codec.cpu;
    }
    sample->codec.wall -= sample->layout.wall;
    sample->codec.cpu -= sample->layout.cpu;
    *out = {result->data(), result->size(), result.get()};
    result.release();
    return 0;
  } catch (...) { return 3; }
}
void bb_entropy_frame_free(Bytes* owner) { delete owner; }
int bb_entropy_table_train(int algorithm, unsigned log, unsigned streams, const unsigned char* training,
                            size_t n, bb_entropy_frame* out, entropy_port::TrainingMeasurement* sample) {
  try {
    auto result = std::make_unique<Bytes>(entropy_port::train_table(static_cast<Algorithm>(algorithm),
                                                                   training, n, log, streams, *sample));
    *out = {result->data(), result->size(), result.get()};
    result.release();
    return 0;
  } catch (const std::runtime_error&) { return 1; }
    catch (...) { return 3; }
}
int bb_entropy_table_open(int algorithm, const unsigned char* model, size_t n, entropy_port::TableCodec** out) {
  try {
    if (n < 8 || model[4] != algorithm) return 1;
    *out = new entropy_port::TableCodec(Bytes(model, model+n));
    return 0;
  } catch (const std::bad_alloc&) { return 2; }
  catch (const std::runtime_error&) { return 1; }
}
int bb_entropy_table_accepts(const entropy_port::TableCodec* codec, const unsigned char* input, size_t n) {
  return codec->accepts(input,n);
}
void bb_entropy_table_close(entropy_port::TableCodec* codec) { delete codec; }
int bb_entropy_table_apply(entropy_port::TableCodec* codec, int encode, const unsigned char* input,
                            size_t n, bb_entropy_frame* out, entropy_port::FrameMeasurement* sample) {
  try {
    auto result = std::make_unique<Bytes>(encode ? codec->encode_block(input, n, *sample)
                                                : codec->decode_block(input, n, *sample));
    *out = {result->data(), result->size(), result.get()};
    result.release();
    return 0;
  } catch (...) { return 3; }
}
}
