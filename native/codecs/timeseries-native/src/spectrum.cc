#include "internal.h"
#include "pocketfft_hdronly.h"

#include <algorithm>
#include <cmath>
#include <complex>
#include <cstring>
#include <new>
#include <vector>

template<typename T>
static int spectrum_transform(int algorithm, int inverse, const T *input,
                                     size_t rows, int norm, int orthogonalize, T *output)
{
    try {
        const pocketfft::shape_t shape{rows}, axes{0};
        const pocketfft::stride_t real_stride{sizeof(T)}, complex_stride{sizeof(std::complex<T>)};
        const size_t length = algorithm == TS_DST ? 2 * rows : rows;
        const int normalization = inverse ? 2 - norm : norm;
        T scale = 1.;
        if (normalization == 1) scale = 1.L / std::sqrt(static_cast<long double>(length));
        if (normalization == 2) scale = 1.L / static_cast<long double>(length);
        if (algorithm == TS_DFT) {
            std::vector<std::complex<T>> frequencies(rows / 2 + 1);
            const size_t bytes = frequencies.size() * sizeof(std::complex<T>);
            if (inverse) {
                std::memcpy(frequencies.data(), input, bytes);
                pocketfft::c2r(shape, complex_stride, real_stride, size_t{0}, false,
                               frequencies.data(), output, scale);
            } else {
                pocketfft::r2c(shape, real_stride, complex_stride, size_t{0}, true,
                               input, frequencies.data(), scale);
                std::memcpy(output, frequencies.data(), bytes);
            }
        } else if (algorithm == TS_DST) {
            pocketfft::dst(shape, real_stride, real_stride, axes, inverse ? 3 : 2,
                           input, output, scale, orthogonalize != 0);
        } else {
            pocketfft::r2r_separable_hartley(shape, real_stride, real_stride, axes, input, output, scale);
            // The selected Hartley convention is Re(FFT)-Im(FFT); this exchanges k and -k.
            std::reverse(output+1, output+rows);
        }
        return TS_OK;
    } catch (const std::bad_alloc &) {
        return TS_MEMORY;
    }
}

extern "C" int ts_spectrum_transform(int a, int inverse, const double *in,
                                     size_t rows, int norm, int orthogonalize, double *out)
{
    return spectrum_transform(a, inverse, in, rows, norm, orthogonalize, out);
}

extern "C" int ts_spectrum_transform_f32(int a, int inverse, const float *in,
                                         size_t rows, int norm, int orthogonalize, float *out)
{
    return spectrum_transform(a, inverse, in, rows, norm, orthogonalize, out);
}
