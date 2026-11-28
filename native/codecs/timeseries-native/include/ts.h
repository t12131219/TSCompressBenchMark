/* Project code: MIT. Public stateless C ABI. See docs/CONTRACT.md. */
#ifndef TS_NATIVE_H
#define TS_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
enum { TS_PMC=1,TS_PAA=2,TS_DFT=3,TS_DCT=4,TS_DWT=5,TS_SWING=6,TS_WP=7,TS_HARD=8,TS_SOFT=9,TS_DST=10,TS_HARTLEY=11 };
enum { TS_OK=0,TS_INVALID=1,TS_CAPACITY=2,TS_FORMAT=3,TS_MEMORY=4 };
/* Finite |x|<=1e20, n<=10^7, eps finite >=0 and <=1e20 for model algs.
   Distinct input/output buffers. No retained pointers. written/count=0 on failure.
   Zero-length input permits NULL. Decode cap and max_values both apply.
   Caller-owned allocation; no library memory is returned. Thread-safe/reentrant. */
size_t ts_bound(size_t n);
int ts_c_encode(int alg,const double*x,size_t n,double eps,uint8_t*out,size_t cap,size_t*written);
int ts_c_decode(const uint8_t*in,size_t bytes,double*out,size_t cap,size_t max_values,size_t*count);
/* Full, untruncated transforms for pipeline composition. alg=3,4,5,7,10,11.
   n is power of 2 in [1,256]. For DFT, frequency storage is interleaved
   real,imag, count=2*(n/2+1); time count=n. Other transforms count=n.
   Input/output count validation precedes kernel. Finite |input|<=1e40.
   No overlapping buffers; inverse is 0 or 1; written=0 on failure. */
int ts_c_transform_full(int alg,int inverse,const double*input,size_t input_count,size_t n,double*out,size_t cap,size_t*written);
/* Threshold coefficients independently, n<=10^7; finite |coeff|<=1e40.
   mode soft=0: hard tau>=0; soft=1: soft tau>0. Separate buffers.
   No clipping to a data-value error bound. */
int ts_c_threshold(const double*input,size_t n,double tau,int soft,double*out);
/* fix2 transform profiles. Power-of-two n<=65536; whole messages or configured
 * blocks use zero padding explicitly in the profile (tails restored at true n).
 * norm=0 backward,1 ortho,2 forward; Haar DWT/WP require ortho=1.
 * level=-1 selects full Haar DWT or min(3,log2 n) WP; >=0 selected depth,
 * truncated to log2(n) on short tails. DCT/DST remain selected type II.
 * Allocation/complete transform included; errors counts zero, output unspecified.
 * C/C++ separate numerical kernels, common config/storage. No internal MT.
 * Non-power-of-two raw transform APIs are outside this padding profile. */
typedef struct {uint32_t block_size;double keep_fraction;int level,norm;double epsilon;} ts_options;
ts_options ts_defaults(int algorithm);
size_t ts_bound_ex(size_t n);
int ts_c_transform_config(int,int,const double*,size_t,size_t,int norm,int level,double*,size_t,size_t*);
int ts_c_encode_ex(int,const double*,size_t,const ts_options*,uint8_t*,size_t,size_t*);
/* Haar transforms extend each layer before downsampling. The boundary mode is
 * stored in TSF2. For these profiles decode_ex recovers the original length. */
enum { TS_HAAR_ZERO, TS_HAAR_CONSTANT, TS_HAAR_SYMMETRIC, TS_HAAR_PERIODIC,
       TS_HAAR_SMOOTH, TS_HAAR_PERIODIZATION, TS_HAAR_REFLECT,
       TS_HAAR_ANTISYMMETRIC, TS_HAAR_ANTIREFLECT };
size_t ts_haar_bound(int algorithm,size_t n,const ts_options*,int boundary);
int ts_c_encode_haar(int,const double*,size_t,const ts_options*,int boundary,uint8_t*,size_t,size_t*);
size_t ts_haar_bound_f32(int algorithm,size_t n,const ts_options*,int boundary);
int ts_c_encode_haar_f32(int,const float*,size_t,const ts_options*,int boundary,uint8_t*,size_t,size_t*);
int ts_c_decode_haar_f32(const uint8_t*,size_t,float*,size_t,size_t,size_t*);
/* DFT, DST-II and Hartley on exact block lengths. Input values, retained
 * coefficients and recovered values must be finite in the selected precision.
 * Orthogonalization applies to DST-II only. */
int ts_c_encode_spectrum(int,const double*,size_t,const ts_options*,int orthogonalize,uint8_t*,size_t,size_t*);
int ts_c_encode_spectrum_f32(int,const float*,size_t,const ts_options*,int orthogonalize,uint8_t*,size_t,size_t*);
int ts_c_decode_spectrum_f32(const uint8_t*,size_t,float*,size_t,size_t,size_t*);
/* Per-window timings sum the measured intervals for consecutive blocks.
 * workspace_bytes describes adapter scratch reused across those blocks. */
typedef struct { uint64_t wall_ns,cpu_ns; } ts_stage_time;
typedef struct {
 ts_stage_time codec,frame,prepare;
 size_t workspace_bytes,coefficient_bytes,retained_bytes,adapted_bytes;
} ts_stage_report;
int ts_c_encode_fixed(int algorithm,const double*,size_t,double,uint8_t*,size_t,size_t*,ts_stage_report*);
int ts_c_decode_fixed(const uint8_t*,size_t,double*,size_t,size_t,size_t*,ts_stage_report*);
int ts_c_encode_blocks(int algorithm,const void*,size_t,const ts_options*,int binary32,int boundary,
                       int orthogonalize,uint8_t*,size_t,size_t*,ts_stage_report*);
int ts_c_decode_blocks(const uint8_t*,size_t,void*,size_t,size_t,size_t*,int binary32,int haar,ts_stage_report*);
/* PAA with an explicit segment count for every block. A block, including
 * the tail, must have at least that many rows. TSF2 preserves the count. */
size_t ts_paa_bound(size_t rows,size_t block,size_t segments);
int ts_c_encode_paa(const double*,size_t rows,size_t block,size_t segments,uint8_t*,size_t,size_t*);
int ts_c_encode_paa_staged(const double*,size_t rows,size_t block,size_t segments,uint8_t*,size_t,size_t*,ts_stage_report*);
int ts_c_decode_ex(const uint8_t*,size_t,double*,size_t,size_t,size_t*);
/* Timestamped model frames: axis header and segment records have separate timings. */
typedef struct {
 ts_stage_time codec,axis,frame;
 size_t header_bytes,segments;
} ts_time_report;
/* Swing with finite float32 values and strictly increasing int64 timestamps.
 * SWT1 carries original timestamps and segments. At least two rows. */
size_t ts_swing_time_bound(size_t n);
int ts_model_values_narrow(const double*,size_t,float*);
int ts_model_values_widen(const float*,size_t,double*);
int ts_swing_encode_time(const float*,const int64_t*,size_t,double,uint8_t*,size_t,size_t*);
int ts_swing_decode_time(const uint8_t*,size_t,float*,int64_t*,size_t,size_t*);
/* PMC-MR with original timestamps in input order. At least one row. */
size_t ts_pmc_time_bound(size_t n);
int ts_pmc_encode_time(const float*,const int64_t*,size_t,double,uint8_t*,size_t,size_t*);
int ts_pmc_decode_time(const uint8_t*,size_t,float*,int64_t*,size_t,size_t*);
int ts_swing_encode_time_staged(const float*,const int64_t*,size_t,double,uint8_t*,size_t,size_t*,ts_time_report*);
int ts_swing_decode_time_staged(const uint8_t*,size_t,float*,int64_t*,size_t,size_t*,ts_time_report*);
int ts_pmc_encode_time_staged(const float*,const int64_t*,size_t,double,uint8_t*,size_t,size_t*,ts_time_report*);
int ts_pmc_decode_time_staged(const uint8_t*,size_t,float*,int64_t*,size_t,size_t*,ts_time_report*);
typedef struct { double encode_seconds,decode_seconds; uint64_t encode_reps,decode_reps,bytes; double checksum; } ts_measurement;
#ifdef __cplusplus
}
#endif
#endif
