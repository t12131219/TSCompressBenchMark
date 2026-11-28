#ifndef ABBA_NATIVE_H
#define ABBA_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Finite binary64, 1..4096 samples. */
size_t af_bound(size_t n);
/* Versioned options. Initialize with af_options_init.
   tol uses squared residuals for norm=2, absolute for 1.
   max_len=0 means unlimited. sorting: 0=norm,1=pca,2=lexi,3=1-norm,4=2-norm.
   scl: ABBA 0=increment, +inf=length, finite positive uses KMeans++/Elkan;
   fABBA/QABBA finite nonnegative length weight. QABBA zero means one upstream.
   Degenerate Ckmeans axes use one-axis k-means; unused centers are compacted. */
typedef struct {
  uint32_t size, version;
  double tol, dtol, alpha, scl;
  uint32_t min_k, max_k, max_len;
  uint32_t norm, sorting, length_bits, increment_bits;
} af_options;
void af_options_init(af_options *, int alg);
typedef struct { double mean, sd; } af_scaling;
int af_abba_normalize(const double *, size_t, double *, af_scaling *);
int af_abba_denormalize(double *, size_t, const af_scaling *);
/* Pack an externally trained model using the same native writer and decoder.
   centers is k interleaved (length,increment) pairs; labels has m entries.
   Normalization and all centers/labels are stored, with no hidden Python state.
   This operation does not train, nor promise an error bound. */
/* af_bound covers a fitted-on-this-block model. A reused model may have
   more centers than symbols; use af_model_bound instead. */
size_t af_model_bound(size_t n, size_t k);
int af_model_encode(size_t n, int alg, double mean, double sd, double start,
                    const double *centers, size_t k, const uint32_t *labels,
                    size_t m, unsigned length_bits, unsigned increment_bits,
                    uint8_t *, size_t, size_t *);

/* Immutable fixed QABBA book; C11 segmentation/nearest-center assignment and
 * complete ABF1/ABF2 or QAF1 storage. No training, Python, or retained input pointers.
 * create copies interleaved raw (length,increment) centers; distances use the
 * writer's dequantized centers. Only tol/max_len/quantization affect reuse.
 * n=2..4096, k=1..4096; values are segmented directly and ties use the first center.
 * QCB2 stores raw centers and the inference configuration, little endian.
 * Every encoded frame still includes the full quantized book. Error counts=0.
 */
typedef struct af_qabba_codebook af_qabba_codebook;
int af_qabba_codebook_create(const double *, size_t, const af_options *, af_qabba_codebook **);
void af_qabba_codebook_free(af_qabba_codebook *);
int af_qabba_codebook_info(const af_qabba_codebook *, af_options *, size_t *);
size_t af_qabba_codebook_size(const af_qabba_codebook *);
int af_qabba_codebook_save(const af_qabba_codebook *, uint8_t *, size_t, size_t *);
int af_qabba_codebook_load(const uint8_t *, size_t, af_qabba_codebook **);
int af_qabba_codebook_encode(const af_qabba_codebook *, const double *, size_t,
                             uint8_t *, size_t, size_t *);

/* Native training methods: 0=aggregation/CKmeans, 1=KMeans++,
 * 2=ABBA incremental, 3=QABBA sampled KMeans. Both k-means paths use 32-bit seeds;
 * QABBA uses one initialization for KMeans and sampled KMeans. */
typedef struct {
 uint32_t size,version;af_options base;
 uint32_t method,max_iter,restarts,symbols,weighted,symmetric;
 uint64_t seed;double sample_rate;
} af_train_options;
void af_train_options_init(af_train_options*,int alg);
/* NaN substitution: 0=zero, 1=mean, 2=median, 3=ffill, 4=bfill.
 * Mean and median require n doubles of scratch. QABBA mean preserves
 * missing positions as zeros during reduction. */
int af_fill(const double *, size_t, unsigned, int qabba, double *, double *scratch, size_t *observed);
/* Segment partitions with shared endpoints, then fit one codebook. */
int af_fabba_encode(const double *, size_t, const af_options *, size_t, unsigned,
                    unsigned, unsigned *, uint8_t *, size_t, size_t *);
int af_abba_encode(const double *, size_t, const af_options *, const af_train_options *,
                   const af_scaling *, unsigned patched, uint8_t *, size_t, size_t *);
/* ABP1 stores the ABF payload and the mean of the patches per symbol.
 * Reconstruction uses rounded center lengths and can change the sample count. */
size_t af_patched_bound(size_t n);
int af_decode_patches(const uint8_t *, size_t, double *, size_t, size_t *, af_scaling *);
/* QABBA byte symbol storage, keeping the quantized ABF codebook unchanged. */
int af_qabba_symbol_ids(const uint8_t *, size_t, uint8_t *, size_t, size_t *, size_t *);
int af_qabba_symbol_restore(const uint8_t *, size_t, const uint8_t *, size_t, uint8_t *, size_t, size_t *);
int af_qabba_symbol_bytes(unsigned, int, const void *, size_t, void *, size_t, size_t *);
/* Segment each series in its value domain, then fit a shared digitizer. */
int af_qabba_codebook_fit_series(const double *, const size_t *, size_t,
                                const af_train_options *, unsigned, af_qabba_codebook **, size_t *, unsigned *);
int af_qabba_codebook_encode_at(const af_qabba_codebook *, const double *, size_t, double,
                               uint8_t *, size_t, size_t *);
int af_qabba_encode(const double *, size_t, double, const af_options *, const af_train_options *,
                    uint8_t *, size_t, size_t *);
/* Release the decoded value buffer with af_values_free. */
int af_decode(const uint8_t *, size_t, double **, size_t *, af_scaling *);
void af_values_free(double *);
int af_qabba_codebook_fit(const double*,size_t,const af_train_options*,af_qabba_codebook**);
#ifdef __cplusplus
}
#endif
#endif
