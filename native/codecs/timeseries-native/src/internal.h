#ifndef TS_INTERNAL_H
#define TS_INTERNAL_H
#include "ts.h"
typedef struct { size_t length; double a,b; } ts_model;
typedef int (*ts_models_fn)(int,const double*,size_t,double,ts_model*,size_t*);
typedef void (*ts_transform_fn)(int,const double*,size_t,double*,int);
typedef struct { ts_models_fn models; ts_transform_fn transform; int (*threshold)(const double*,size_t,double,int,double*); } ts_kernels;
#ifdef __cplusplus
extern "C" {
#endif
int ts_c_extended_kernel(int,const double*,size_t,double*,int,int);
int ts_cpp_extended_kernel(int,const double*,size_t,double*,int,int);
typedef struct {int depth; size_t length[17], count;} ts_haar_layout;
int ts_haar_shape(size_t,int,int,int,ts_haar_layout*);
void ts_haar_forward(int,const ts_haar_layout*,int,double*,double*,double*);
void ts_haar_inverse(int,const ts_haar_layout*,const double*,double*,double*,double*);
void ts_haar_forward_f32(int,const ts_haar_layout*,int,float*,float*,float*);
void ts_haar_inverse_f32(int,const ts_haar_layout*,const float*,float*,float*,float*);
int ts_spectrum_transform(int,int,const double*,size_t,int,int,double*);
int ts_spectrum_transform_f32(int,int,const float*,size_t,int,int,float*);
int ts_transform_config_impl(int,int,int,const double*,size_t,size_t,int,int,double*,size_t,size_t*);
int ts_encode(const ts_kernels*,int,const double*,size_t,double,uint8_t*,size_t,size_t*);
int ts_decode(const ts_kernels*,const uint8_t*,size_t,double*,size_t,size_t,size_t*);
int ts_encode_fixed(const ts_kernels*,int,const double*,size_t,double,uint8_t*,size_t,size_t*,ts_stage_report*);
int ts_decode_fixed(const ts_kernels*,const uint8_t*,size_t,double*,size_t,size_t,size_t*,ts_stage_report*);
int ts_transform_full(const ts_kernels*,int,int,const double*,size_t,size_t,double*,size_t,size_t*);
int ts_c_models(int,const double*,size_t,double,ts_model*,size_t*);
void ts_c_transform(int,const double*,size_t,double*,int);
#ifdef __cplusplus
}
#endif
#endif
