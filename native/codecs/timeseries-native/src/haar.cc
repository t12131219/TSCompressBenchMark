#include "internal.h"
#include <string.h>

int ts_haar_shape(size_t rows, int level, int packet, int boundary, ts_haar_layout *layout)
{
    if (level < 0) {
        level = 0;
        for (size_t n = rows; n > 1; n /= 2) ++level;
    }
    layout->depth = level;
    layout->length[0] = rows;
    size_t details = 0;
    for (int i = 0; i < level; ++i) {
        size_t n = layout->length[i];
        if (n == 1 && (boundary == TS_HAAR_REFLECT || boundary == TS_HAAR_ANTIREFLECT))
            return TS_INVALID;
        layout->length[i+1] = (n+1)/2;
        details += layout->length[i+1];
    }
    size_t leaf = layout->length[level];
    layout->count = packet ? leaf * ((size_t)1 << level) : leaf + details;
    return TS_OK;
}

template<class T>
static T right_edge(const T *x, size_t n, int boundary)
{
    T last = x[n-1];
    switch (boundary) {
    case TS_HAAR_ZERO: return 0.;
    case TS_HAAR_PERIODIC: return x[0];
    case TS_HAAR_REFLECT: return x[n-2];
    case TS_HAAR_ANTISYMMETRIC: return -last;
    case TS_HAAR_SMOOTH:
    case TS_HAAR_ANTIREFLECT: return n == 1 ? last : last + (last - x[n-2]);
    default: return last;
    }
}

/* Analysis accumulates the right tap first; synthesis adds detail to approximation. */
template<class T>
static void split(const T *x, size_t n, int boundary, T *lo, T *hi)
{
    constexpr T tap = T(0.7071067811865475244);
    for (size_t i = 0; i < n/2; ++i) {
        T a = tap*x[2*i], b = tap*x[2*i+1];
        lo[i] = (T(0)+b)+a;
        hi[i] = (T(0)-b)+a;
    }
    if (n%2) {
        T a = tap*x[n-1], b = tap*right_edge(x,n,boundary);
        lo[n/2] = (T(0)+b)+a;
        hi[n/2] = (T(0)-b)+a;
    }
}

template<class T>
static void join(const T *lo, const T *hi, size_t n, T *x)
{
    constexpr T tap = T(0.7071067811865475244);
    for (size_t i = 0; i < (n+1)/2; ++i) {
        T a = tap*lo[i], b = tap*hi[i];
        x[2*i] = (T(0)+a)+b;
        if (2*i+1 < n) x[2*i+1] = (T(0)+a)-b;
    }
}

template<class T>
static void forward(int packet, const ts_haar_layout *s, int boundary,
                     T *input, T *coeff, T *work)
{
    size_t leaf = s->length[s->depth];
    if (packet) {
        for (int i = 0; i < s->depth; ++i) {
            size_t n = s->length[i], half = s->length[i+1], nodes = (size_t)1 << i;
            for (size_t j = 0; j < nodes; ++j)
                split(input+j*n,n,boundary,work+2*j*half,work+(2*j+1)*half);
            T *swap = input; input = work; work = swap;
        }
        size_t nodes = (size_t)1 << s->depth;
        for (size_t j = 0; j < nodes; ++j)
            memcpy(coeff+j*leaf,input+(j^(j>>1))*leaf,leaf*sizeof(T));
    } else {
        size_t offset = s->count;
        for (int i = 0; i < s->depth; ++i) {
            offset -= s->length[i+1];
            split(input,s->length[i],boundary,work,coeff+offset);
            T *swap = input; input = work; work = swap;
        }
        memcpy(coeff,input,leaf*sizeof(T));
    }
}

template<class T>
static void inverse(int packet, const ts_haar_layout *s, const T *coeff,
                     T *output, T *work, T *spare)
{
    size_t leaf = s->length[s->depth];
    if (packet) {
        size_t nodes = (size_t)1 << s->depth;
        for (size_t j = 0; j < nodes; ++j)
            memcpy(work+(j^(j>>1))*leaf,coeff+j*leaf,leaf*sizeof(T));
        for (int i = s->depth; i > 0; --i) {
            size_t n = s->length[i-1], half = s->length[i];
            nodes /= 2;
            for (size_t j = 0; j < nodes; ++j)
                join(work+2*j*half,work+(2*j+1)*half,n,spare+j*n);
            T *swap = work; work = spare; spare = swap;
        }
    } else {
        memcpy(work,coeff,leaf*sizeof(T));
        size_t offset = leaf;
        for (int i = s->depth; i > 0; --i) {
            join(work,coeff+offset,s->length[i-1],spare);
            offset += s->length[i];
            T *swap = work; work = spare; spare = swap;
        }
    }
    memcpy(output,work,s->length[0]*sizeof(T));
}

void ts_haar_forward(int packet, const ts_haar_layout *s, int boundary,
                     double *input, double *coeff, double *work)
{
    forward(packet, s, boundary, input, coeff, work);
}

void ts_haar_inverse(int packet, const ts_haar_layout *s, const double *coeff,
                     double *output, double *work, double *spare)
{
    inverse(packet, s, coeff, output, work, spare);
}

void ts_haar_forward_f32(int packet, const ts_haar_layout *s, int boundary,
                         float *input, float *coeff, float *work)
{
    forward(packet, s, boundary, input, coeff, work);
}

void ts_haar_inverse_f32(int packet, const ts_haar_layout *s, const float *coeff,
                         float *output, float *work, float *spare)
{
    inverse(packet, s, coeff, output, work, spare);
}
