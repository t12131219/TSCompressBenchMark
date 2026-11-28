#include "internal.h"
#include "turborc.h"
#include <fenv.h>
#include <stdio.h>
/* TurboRC expects CLI verbosity global, kept silent in embedded adapter. */
int verbose = 0;
#define HSIZE 80u
#define MAX_N 10000000u
#define MAX_BYTES (128u * 1024u * 1024u)
static void put(uint8_t *p, uint64_t n, int bytes) {
  for (int i = 0; i < bytes; i++)
    p[i] = (uint8_t)(n >> (8 * i));
}
static uint64_t get(const uint8_t *p, int bytes) {
  uint64_t n = 0;
  for (int i = 0; i < bytes; i++)
    n |= (uint64_t)p[i] << (8 * i);
  return n;
}
static void fput(uint8_t *p, double x) {
  uint64_t u;
  memcpy(&u, &x, 8);
  put(p, u, 8);
}
static double fget(const uint8_t *p) {
  uint64_t u = get(p, 8);
  double x;
  memcpy(&x, &u, 8);
  return x;
}
static const uint32_t crc_table[256] = {
    0x00000000u, 0x77073096u, 0xee0e612cu, 0x990951bau, 0x076dc419u,
    0x706af48fu, 0xe963a535u, 0x9e6495a3u, 0x0edb8832u, 0x79dcb8a4u,
    0xe0d5e91eu, 0x97d2d988u, 0x09b64c2bu, 0x7eb17cbdu, 0xe7b82d07u,
    0x90bf1d91u, 0x1db71064u, 0x6ab020f2u, 0xf3b97148u, 0x84be41deu,
    0x1adad47du, 0x6ddde4ebu, 0xf4d4b551u, 0x83d385c7u, 0x136c9856u,
    0x646ba8c0u, 0xfd62f97au, 0x8a65c9ecu, 0x14015c4fu, 0x63066cd9u,
    0xfa0f3d63u, 0x8d080df5u, 0x3b6e20c8u, 0x4c69105eu, 0xd56041e4u,
    0xa2677172u, 0x3c03e4d1u, 0x4b04d447u, 0xd20d85fdu, 0xa50ab56bu,
    0x35b5a8fau, 0x42b2986cu, 0xdbbbc9d6u, 0xacbcf940u, 0x32d86ce3u,
    0x45df5c75u, 0xdcd60dcfu, 0xabd13d59u, 0x26d930acu, 0x51de003au,
    0xc8d75180u, 0xbfd06116u, 0x21b4f4b5u, 0x56b3c423u, 0xcfba9599u,
    0xb8bda50fu, 0x2802b89eu, 0x5f058808u, 0xc60cd9b2u, 0xb10be924u,
    0x2f6f7c87u, 0x58684c11u, 0xc1611dabu, 0xb6662d3du, 0x76dc4190u,
    0x01db7106u, 0x98d220bcu, 0xefd5102au, 0x71b18589u, 0x06b6b51fu,
    0x9fbfe4a5u, 0xe8b8d433u, 0x7807c9a2u, 0x0f00f934u, 0x9609a88eu,
    0xe10e9818u, 0x7f6a0dbbu, 0x086d3d2du, 0x91646c97u, 0xe6635c01u,
    0x6b6b51f4u, 0x1c6c6162u, 0x856530d8u, 0xf262004eu, 0x6c0695edu,
    0x1b01a57bu, 0x8208f4c1u, 0xf50fc457u, 0x65b0d9c6u, 0x12b7e950u,
    0x8bbeb8eau, 0xfcb9887cu, 0x62dd1ddfu, 0x15da2d49u, 0x8cd37cf3u,
    0xfbd44c65u, 0x4db26158u, 0x3ab551ceu, 0xa3bc0074u, 0xd4bb30e2u,
    0x4adfa541u, 0x3dd895d7u, 0xa4d1c46du, 0xd3d6f4fbu, 0x4369e96au,
    0x346ed9fcu, 0xad678846u, 0xda60b8d0u, 0x44042d73u, 0x33031de5u,
    0xaa0a4c5fu, 0xdd0d7cc9u, 0x5005713cu, 0x270241aau, 0xbe0b1010u,
    0xc90c2086u, 0x5768b525u, 0x206f85b3u, 0xb966d409u, 0xce61e49fu,
    0x5edef90eu, 0x29d9c998u, 0xb0d09822u, 0xc7d7a8b4u, 0x59b33d17u,
    0x2eb40d81u, 0xb7bd5c3bu, 0xc0ba6cadu, 0xedb88320u, 0x9abfb3b6u,
    0x03b6e20cu, 0x74b1d29au, 0xead54739u, 0x9dd277afu, 0x04db2615u,
    0x73dc1683u, 0xe3630b12u, 0x94643b84u, 0x0d6d6a3eu, 0x7a6a5aa8u,
    0xe40ecf0bu, 0x9309ff9du, 0x0a00ae27u, 0x7d079eb1u, 0xf00f9344u,
    0x8708a3d2u, 0x1e01f268u, 0x6906c2feu, 0xf762575du, 0x806567cbu,
    0x196c3671u, 0x6e6b06e7u, 0xfed41b76u, 0x89d32be0u, 0x10da7a5au,
    0x67dd4accu, 0xf9b9df6fu, 0x8ebeeff9u, 0x17b7be43u, 0x60b08ed5u,
    0xd6d6a3e8u, 0xa1d1937eu, 0x38d8c2c4u, 0x4fdff252u, 0xd1bb67f1u,
    0xa6bc5767u, 0x3fb506ddu, 0x48b2364bu, 0xd80d2bdau, 0xaf0a1b4cu,
    0x36034af6u, 0x41047a60u, 0xdf60efc3u, 0xa867df55u, 0x316e8eefu,
    0x4669be79u, 0xcb61b38cu, 0xbc66831au, 0x256fd2a0u, 0x5268e236u,
    0xcc0c7795u, 0xbb0b4703u, 0x220216b9u, 0x5505262fu, 0xc5ba3bbeu,
    0xb2bd0b28u, 0x2bb45a92u, 0x5cb36a04u, 0xc2d7ffa7u, 0xb5d0cf31u,
    0x2cd99e8bu, 0x5bdeae1du, 0x9b64c2b0u, 0xec63f226u, 0x756aa39cu,
    0x026d930au, 0x9c0906a9u, 0xeb0e363fu, 0x72076785u, 0x05005713u,
    0x95bf4a82u, 0xe2b87a14u, 0x7bb12baeu, 0x0cb61b38u, 0x92d28e9bu,
    0xe5d5be0du, 0x7cdcefb7u, 0x0bdbdf21u, 0x86d3d2d4u, 0xf1d4e242u,
    0x68ddb3f8u, 0x1fda836eu, 0x81be16cdu, 0xf6b9265bu, 0x6fb077e1u,
    0x18b74777u, 0x88085ae6u, 0xff0f6a70u, 0x66063bcau, 0x11010b5cu,
    0x8f659effu, 0xf862ae69u, 0x616bffd3u, 0x166ccf45u, 0xa00ae278u,
    0xd70dd2eeu, 0x4e048354u, 0x3903b3c2u, 0xa7672661u, 0xd06016f7u,
    0x4969474du, 0x3e6e77dbu, 0xaed16a4au, 0xd9d65adcu, 0x40df0b66u,
    0x37d83bf0u, 0xa9bcae53u, 0xdebb9ec5u, 0x47b2cf7fu, 0x30b5ffe9u,
    0xbdbdf21cu, 0xcabac28au, 0x53b39330u, 0x24b4a3a6u, 0xbad03605u,
    0xcdd70693u, 0x54de5729u, 0x23d967bfu, 0xb3667a2eu, 0xc4614ab8u,
    0x5d681b02u, 0x2a6f2b94u, 0xb40bbe37u, 0xc30c8ea1u, 0x5a05df1bu,
    0x2d02ef8du,
};
static uint32_t crc(const uint8_t *p, size_t n) {
  uint32_t c = ~0u;
  for (size_t i = 0; i < n; i++) {
    uint8_t byte = (i >= 64 && i < 68) ? 0 : p[i];
    c = crc_table[(c ^ byte) & 255] ^ (c >> 8);
  }
  return ~c;
}
static int config(size_t n, uint32_t b, uint32_t s, double eps) {
  return n <= MAX_N && hi_hierarchy_params(n, b, s, eps);
}
/* Exactly np.save v1.0 little-endian float16 1-D header, NumPy 1.24. */
static size_t npy_header(uint8_t *p, size_t count) {
  char dict[128];
  int chars = snprintf(
      dict, sizeof(dict),
      "{'descr': '<f2', 'fortran_order': False, 'shape': (%zu,), }", count);
  size_t len = ((10 + (size_t)chars + 1 + 63) / 64) * 64;
  if (p) {
    memcpy(p, "\x93NUMPY\x01\x00", 8);
    put(p + 8, len - 10, 2);
    memset(p + 10, ' ', len - 10);
    memcpy(p + 10, dict, (size_t)chars);
    p[len - 1] = '\n';
  }
  return len;
}
int hire_pack(const uint16_t *codes, size_t count, size_t n, uint32_t b,
              uint32_t s, double eps, double lo, double hi, uint8_t **out,
              size_t *length) {
  hi_execution_begin();
  if (out)
    *out = NULL;
  if (length)
    *length = 0;
  if (!out || !length || !codes || !config(n, b, s, eps) || !isfinite(lo) ||
      !isfinite(hi) || hi < lo || !isfinite(hi - lo))
    return -1;
  size_t nb = n / b, expected = nb * hi_cells(b, s);
  if (count != expected)
    return -1;
  size_t nh = npy_header(NULL, count), raw = nh + 2 * count;
  if (raw > MAX_BYTES)
    return -1;
  uint8_t *in = (uint8_t *)calloc(raw + 262144 + 4096, 1);
  uint8_t *data = (uint8_t *)calloc(HSIZE + raw * 2 + 262144 + 4096, 1);
  if (!in || !data) {
    free(in);
    free(data);
    return -2;
  }
  npy_header(in, count);
  for (size_t i = 0; i < count; i++)
    put(in + nh + 2 * i, codes[i], 2);
  size_t compressed = hi_entropy_encode(in, raw, data + HSIZE);
  if (!compressed || compressed > raw) {
    free(in);
    free(data);
    return -1;
  }
  memcpy(data, "HIR1", 4);
  put(data + 4, 1, 4);
  put(data + 8, n, 8);
  put(data + 16, b, 4);
  put(data + 20, s, 4);
  fput(data + 24, eps);
  fput(data + 32, lo);
  fput(data + 40, hi);
  put(data + 48, raw, 8);
  put(data + 56, compressed, 8);
  put(data + 68, 1, 4);
  put(data + 72, 9, 4);
  put(data + 76, compressed == raw, 4);
  put(data + 64, crc(data, HSIZE + compressed), 4);
  free(in);
  *out = data;
  *length = HSIZE + compressed;
  return 0;
}
int hire_unpack(const uint8_t *data, size_t len, uint16_t **codes,
                size_t *count, size_t *n, uint32_t *b, uint32_t *s, double *eps,
                double *lo, double *hi) {
  hi_execution_begin();
  if (codes)
    *codes = NULL;
  if (count)
    *count = 0;
  if (!codes || !count || !n || !b || !s || !eps || !lo || !hi || !data ||
      len < HSIZE || len > MAX_BYTES + HSIZE || memcmp(data, "HIR1", 4) ||
      get(data + 4, 4) != 1)
    return -1;
  *n = get(data + 8, 8);
  *b = (uint32_t)get(data + 16, 4);
  *s = (uint32_t)get(data + 20, 4);
  *eps = fget(data + 24);
  *lo = fget(data + 32);
  *hi = fget(data + 40);
  if (!config(*n, *b, *s, *eps) || !isfinite(*lo) || !isfinite(*hi) ||
      *hi < *lo || !isfinite(*hi - *lo))
    return -1;
  size_t cnt = (*n / *b) * hi_cells(*b, *s),
         nh = npy_header(NULL, cnt), raw = nh + 2 * cnt;
  size_t clen = len - HSIZE;
  unsigned flags = (unsigned)get(data + 76, 4);
  if (raw > MAX_BYTES || raw != get(data + 48, 8) ||
      clen != get(data + 56, 8) || !clen || clen > raw ||
      get(data + 68, 4) != 1 || get(data + 72, 4) != 9 || flags > 1 ||
      flags != (clen == raw) || get(data + 64, 4) != crc(data, len))
    return -1;
  uint8_t *in = (uint8_t *)calloc(clen + 4096, 1);
  uint8_t *result = (uint8_t *)calloc(raw + 262144 + 4096, 1);
  uint16_t *output = (uint16_t *)malloc(cnt * sizeof(uint16_t));
  if (!in || !result || !output) {
    free(in);
    free(result);
    free(output);
    return -2;
  }
  memcpy(in, data + HSIZE, clen);
  if (flags)
    memcpy(result, in, raw);
  else
    hi_entropy_decode(in, raw, result);
  uint8_t hdr[256];
  npy_header(hdr, cnt);
  if (memcmp(result, hdr, nh)) {
    free(in);
    free(result);
    free(output);
    return -1;
  }
  for (size_t i = 0; i < cnt; i++) {
    output[i] = (uint16_t)get(result + nh + 2 * i, 2);
    if (!isfinite(hi_unhalf(output[i]))) {
      free(in);
      free(result);
      free(output);
      return -1;
    }
  }
  free(in);
  free(result);
  *codes = output;
  *count = cnt;
  return 0;
}
int hi_encode(const double *x, size_t n, double eps, uint32_t b, uint32_t s,
              uint8_t **out, size_t *len, hi_encoder encode) {
  hi_execution_begin();
  if (out)
    *out = NULL;
  if (len)
    *len = 0;
  if (!hire_cpu_supported())
    return -4;
  if (!out || !len || !x || !config(n, b, s, eps))
    return -1;
  if (fegetround() != FE_TONEAREST)
    return -3;
  hi_adapter_clock preparation = hi_adapter_start();
  double lo = x[0], hi = x[0];
  for (size_t i = 0; i < n; i++) {
    if (!isfinite(x[i]))
      return -1;
    if (x[i] < lo)
      lo = x[i];
    if (x[i] > hi)
      hi = x[i];
  }
  double range = hi - lo;
  if (!isfinite(range))
    return -1;
  size_t nb = n / b, total = nb * b, cnt = nb * hi_cells(b, s);
  double *norm = (double *)malloc(total * sizeof(double));
  if (!norm)
    return -2;
  for (size_t i = 0; i < total; i++)
    norm[i] = range ? (x[i] - lo) / range : 0;
  hi_adapter_end(preparation, n * sizeof(double), total * sizeof(double), total * sizeof(double));
  uint16_t *codes = (uint16_t *)malloc(cnt * sizeof(uint16_t));
  if (!codes) {
    free(norm);
    return -2;
  }
  int status = encode(norm, nb, b, s, eps, codes);
  free(norm);
  if (!status)
    status = hire_pack(codes, cnt, n, b, s, eps, lo, hi, out, len);
  free(codes);
  return status;
}
int hi_decode(const uint8_t *x, size_t bytes, double request, double **out,
              size_t *len, hi_decoder decode) {
  hi_execution_begin();
  if (out)
    *out = NULL;
  if (len)
    *len = 0;
  if (!hire_cpu_supported())
    return -4;
  if (!out || !len || (!isfinite(request) || request < 0) || fegetround() != FE_TONEAREST)
    return -1;
  uint16_t *codes = NULL;
  size_t cnt, n;
  uint32_t b, s;
  double eps, lo, hi;
  int status = hire_unpack(x, bytes, &codes, &cnt, &n, &b, &s, &eps, &lo, &hi);
  if (status)
    return status;
  size_t nb = n / b;
  double *values = (double *)malloc(n * sizeof(double));
  if (!values) {
    free(codes);
    return -2;
  }
  status = decode(codes, nb, b, s, eps, request, values);
  free(codes);
  if (status) {
    free(values);
    return status;
  }
  hi_adapter_clock restoration = hi_adapter_start();
  for (size_t i = 0; i < n; i++) {
    double normalized = i < nb * b ? values[i] : 0.0;
    values[i] = normalized * (hi - lo) + lo;
    if (!isfinite(values[i])) {
      free(values);
      return -1;
    }
  }
  hi_adapter_end(restoration, nb * b * sizeof(double), n * sizeof(double), 0);
  *out = values;
  *len = n;
  return 0;
}
void hire_free(void *p) { free(p); }
const char *hire_version(void) {
  return "hire-native/1 HIR1 TRC310c5fe libsais-c284ba8";
}
