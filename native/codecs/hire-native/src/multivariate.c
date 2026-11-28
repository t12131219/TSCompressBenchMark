#include "internal.h"
#include "turborc.h"
#include <fenv.h>
#include <stdio.h>

#define MV_FIXED 80u
#define MV_MAX_VALUES 10000000u
#define MV_MAX_COLUMNS 1024u
#define MV_MAX_RAW (128u * 1024u * 1024u)

/* Matrix adapter shared by independent C and C++ hierarchy engines.
 * The normalized buffer is [column][block][sample]. Passing all p*nb blocks
 * together makes the hierarchy engine emit [cell][column][block], exactly
 * the upstream vstack(...).astype(half).flatten(order='F') layout. */
static void mv_put(uint8_t *p, uint64_t value, unsigned bytes) {
  for (unsigned i = 0; i < bytes; ++i)
    p[i] = (uint8_t)(value >> (8 * i));
}
static uint64_t mv_get(const uint8_t *p, unsigned bytes) {
  uint64_t value = 0;
  for (unsigned i = 0; i < bytes; ++i)
    value |= (uint64_t)p[i] << (8 * i);
  return value;
}
static void mv_fput(uint8_t *p, double x) {
  uint64_t bits;
  memcpy(&bits, &x, 8);
  mv_put(p, bits, 8);
}
static double mv_fget(const uint8_t *p) {
  uint64_t bits = mv_get(p, 8);
  double x;
  memcpy(&x, &bits, 8);
  return x;
}
/* Local immutable table; same IEEE CRC as HIR1, independently checked by zlib.
 */
static const uint32_t mv_crc_table[256] = {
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

static uint32_t mv_crc(const uint8_t *p, size_t bytes) {
  uint32_t crc = ~0u;
  for (size_t i = 0; i < bytes; ++i) {
    uint8_t byte = (i >= 64 && i < 68) ? 0 : p[i];
    crc = mv_crc_table[(crc ^ byte) & 255] ^ (crc >> 8);
  }
  return ~crc;
}
static size_t mv_npy_header(uint8_t *p, size_t cells) {
  char dict[128];
  int k = snprintf(
      dict, sizeof(dict),
      "{'descr': '<f2', 'fortran_order': False, 'shape': (%zu,), }", cells);
  size_t size = ((10 + (size_t)k + 1 + 63) / 64) * 64;
  if (p) {
    memcpy(p, "\x93NUMPY\x01\x00", 8);
    mv_put(p + 8, size - 10, 2);
    memset(p + 10, ' ', size - 10);
    memcpy(p + 10, dict, (size_t)k);
    p[size - 1] = '\n';
  }
  return size;
}
typedef struct {
  size_t rows, cols, blocks, total_blocks, encoded_values, cells, npy, head;
  uint32_t block, start;
  double epsilon;
} mv_shape;
static int mv_config(size_t n, size_t p, uint32_t b, uint32_t s, double eps,
                     mv_shape *v) {
  if (!p || p > MV_MAX_COLUMNS || n > MV_MAX_VALUES / p ||
      !hi_hierarchy_params(n, b, s, eps))
    return -1;
  v->rows = n;
  v->cols = p;
  v->block = b;
  v->start = s;
  v->epsilon = eps;
  v->blocks = n / b;
  if (v->blocks > SIZE_MAX / p)
    return -1;
  v->total_blocks = v->blocks * p;
  if (v->total_blocks > SIZE_MAX / b)
    return -1;
  v->encoded_values = v->total_blocks * b;
  size_t width = hi_cells(b, s);
  if (v->total_blocks > (MV_MAX_RAW - 256) / 2 / width ||
      v->encoded_values > SIZE_MAX / sizeof(double))
    return -1;
  v->cells = v->total_blocks * width;
  v->npy = mv_npy_header(NULL, v->cells) + 2 * v->cells;
  v->head = MV_FIXED + 16 * p;
  return v->npy > MV_MAX_RAW ? -1 : 0;
}
static int mv_pack(const uint16_t *codes, const double *bounds,
                   const mv_shape *v, uint8_t **output, size_t *length) {
  /* Automatic TurboRC sampling writes256KiB even for shorter logical NPY.
   * Staging extra bytes are never part of the logical stream or raw count. */
  uint8_t *source = (uint8_t *)calloc(v->npy + 262144 + 4096, 1);
  uint8_t *frame = (uint8_t *)calloc(v->head + 2 * v->npy + 262144 + 4096, 1);
  if (!source || !frame) {
    free(source);
    free(frame);
    return -2;
  }
  size_t nh = mv_npy_header(source, v->cells);
  for (size_t i = 0; i < v->cells; ++i)
    mv_put(source + nh + 2 * i, codes[i], 2);
  size_t compressed = hi_entropy_encode(source, v->npy, frame + v->head);
  free(source);
  if (!compressed || compressed > v->npy) {
    free(frame);
    return -1;
  }
  memcpy(frame, "HIM1", 4);
  mv_put(frame + 4, 1, 4);
  mv_put(frame + 8, v->rows, 8);
  mv_put(frame + 16, v->cols, 4);
  mv_put(frame + 20, v->block, 4);
  mv_put(frame + 24, v->start, 4);
  mv_put(frame + 28, v->head, 4);
  mv_fput(frame + 32, v->epsilon);
  mv_put(frame + 40, v->npy, 8);
  mv_put(frame + 48, compressed, 8);
  mv_put(frame + 56, v->cells, 8);
  mv_put(frame + 68, 1, 4);
  mv_put(frame + 72, 9, 4);
  mv_put(frame + 76, compressed == v->npy, 4);
  for (size_t j = 0; j < v->cols; ++j) {
    mv_fput(frame + 80 + 16 * j, bounds[2 * j]);
    mv_fput(frame + 88 + 16 * j, bounds[2 * j + 1]);
  }
  mv_put(frame + 64, mv_crc(frame, v->head + compressed), 4);
  *output = frame;
  *length = v->head + compressed;
  return 0;
}
static int mv_unpack(const uint8_t *frame, size_t bytes, mv_shape *v,
                     uint16_t **codes, double **bounds) {
  if (!frame || bytes < MV_FIXED ||
      bytes > MV_MAX_RAW + MV_FIXED + 16 * MV_MAX_COLUMNS ||
      memcmp(frame, "HIM1", 4) || mv_get(frame + 4, 4) != 1)
    return -1;
  uint64_t n = mv_get(frame + 8, 8);
  if (n > SIZE_MAX)
    return -1;
  int rc = mv_config((size_t)n, (size_t)mv_get(frame + 16, 4),
                     (uint32_t)mv_get(frame + 20, 4),
                     (uint32_t)mv_get(frame + 24, 4), mv_fget(frame + 32), v);
  if (rc || v->head > bytes || mv_get(frame + 28, 4) != v->head ||
      mv_get(frame + 40, 8) != v->npy ||
      mv_get(frame + 48, 8) != bytes - v->head ||
      mv_get(frame + 56, 8) != v->cells || bytes == v->head ||
      bytes - v->head > v->npy || mv_get(frame + 68, 4) != 1 ||
      mv_get(frame + 72, 4) != 9 ||
      mv_get(frame + 76, 4) != (bytes - v->head == v->npy) ||
      mv_get(frame + 64, 4) != mv_crc(frame, bytes))
    return -1;
  double *meta = (double *)malloc(2 * v->cols * sizeof(double));
  if (!meta)
    return -2;
  for (size_t j = 0; j < v->cols; ++j) {
    double lo = mv_fget(frame + 80 + 16 * j), hi = mv_fget(frame + 88 + 16 * j);
    if (!isfinite(lo) || !isfinite(hi) || hi < lo || !isfinite(hi - lo)) {
      free(meta);
      return -1;
    }
    meta[2 * j] = lo;
    meta[2 * j + 1] = hi;
  }
  size_t clen = bytes - v->head;
  uint8_t *source = (uint8_t *)calloc(clen + 4096, 1);
  uint8_t *npy = (uint8_t *)calloc(v->npy + 4096, 1);
  uint16_t *q = (uint16_t *)malloc(v->cells * sizeof(uint16_t));
  if (!source || !npy || !q) {
    free(meta);
    free(source);
    free(npy);
    free(q);
    return -2;
  }
  memcpy(source, frame + v->head, clen);
  if (clen == v->npy)
    memcpy(npy, source, v->npy);
  else
    hi_entropy_decode(source, v->npy, npy);
  uint8_t header[256];
  size_t nh = mv_npy_header(header, v->cells);
  if (memcmp(npy, header, nh))
    rc = -1;
  for (size_t i = 0; !rc && i < v->cells; ++i) {
    q[i] = (uint16_t)mv_get(npy + nh + 2 * i, 2);
    if (!isfinite(hi_unhalf(q[i])))
      rc = -1;
  }
  free(source);
  free(npy);
  if (rc) {
    free(meta);
    free(q);
    return rc;
  }
  *codes = q;
  *bounds = meta;
  return 0;
}
int hi_mv_encode(const double *x, size_t rows, size_t cols, double eps,
                 uint32_t b, uint32_t s, uint8_t **out, size_t *bytes,
                 hi_encoder encoder) {
  hi_execution_begin();
  if (out)
    *out = NULL;
  if (bytes)
    *bytes = 0;
  if (!hire_cpu_supported())
    return -4;
  if (!out || !bytes || !x)
    return -1;
  mv_shape v;
  if (mv_config(rows, cols, b, s, eps, &v))
    return -1;
  if (fegetround() != FE_TONEAREST)
    return -3;
  hi_adapter_clock preparation = hi_adapter_start();
  double *meta = (double *)malloc(2 * cols * sizeof(double));
  double *norm = (double *)malloc(v.encoded_values * sizeof(double));
  if (!meta || !norm) {
    free(meta);
    free(norm);
    return -2;
  }
  size_t encoded_rows = v.blocks * v.block;
  int rc = 0;
  for (size_t j = 0; j < cols && !rc; ++j) {
    double lo = x[j], hi = x[j];
    for (size_t i = 0; i < rows; ++i) {
      double value = x[i * cols + j];
      if (!isfinite(value)) {
        rc = -1;
        break;
      }
      if (value < lo)
        lo = value;
      if (value > hi)
        hi = value;
    }
    double range = hi - lo;
    if (!isfinite(range)) {
      rc = -1;
      break;
    }
    meta[2 * j] = lo;
    meta[2 * j + 1] = hi;
    for (size_t i = 0; !rc && i < encoded_rows; ++i)
      norm[j * encoded_rows + i] = range ? (x[i * cols + j] - lo) / range : 0;
  }
  hi_adapter_end(preparation, rows * cols * sizeof(double), v.encoded_values * sizeof(double),
                 (v.encoded_values + 2 * cols) * sizeof(double));
  uint16_t *q = NULL;
  if (!rc) {
    q = (uint16_t *)malloc(v.cells * sizeof(uint16_t));
    rc = q ? encoder(norm, v.total_blocks, v.block, s, eps, q) : -2;
  }
  free(norm);
  if (!rc)
    rc = mv_pack(q, meta, &v, out, bytes);
  free(meta);
  free(q);
  return rc;
}
int hi_mv_decode(const uint8_t *frame, size_t bytes, double request,
                 double **out, size_t *rows, size_t *cols, hi_decoder decoder) {
  hi_execution_begin();
  if (out)
    *out = NULL;
  if (rows)
    *rows = 0;
  if (cols)
    *cols = 0;
  if (!hire_cpu_supported())
    return -4;
  if (!out || !rows || !cols || (!isfinite(request) || request < 0))
    return -1;
  if (fegetround() != FE_TONEAREST)
    return -3;
  mv_shape v;
  uint16_t *q = NULL;
  double *meta = NULL;
  int rc = mv_unpack(frame, bytes, &v, &q, &meta);
  if (rc)
    return rc;
  double *norm = (double *)malloc(v.encoded_values * sizeof(double));
  rc = norm ? decoder(q, v.total_blocks, v.block, v.start, v.epsilon, request, norm) : -2;
  free(q);
  if (rc) {
    free(norm);
    free(meta);
    return rc;
  }
  hi_adapter_clock restoration = hi_adapter_start();
  size_t complete = v.rows * v.cols * sizeof(double);
  double *values = (double *)malloc(complete);
  if (!values)
    rc = -2;
  size_t encoded_rows = v.blocks * v.block;
  for (size_t j = 0; !rc && j < v.cols; ++j) {
    double lo = meta[2 * j], range = meta[2 * j + 1] - lo;
    for (size_t i = 0; i < v.rows; ++i) {
      double normalized = i < encoded_rows ? norm[j * encoded_rows + i] : 0.0;
      double value = normalized * range + lo;
      if (!isfinite(value)) {
        rc = -1;
        break;
      }
      values[i * v.cols + j] = value;
    }
  }
  hi_adapter_end(restoration, v.encoded_values * sizeof(double), complete, complete);
  free(norm);
  free(meta);
  if (rc) {
    free(values);
    return rc;
  }
  *out = values;
  *rows = v.rows;
  *cols = v.cols;
  return 0;
}
int hire_c_mv_encode(const double *x, size_t n, size_t p, double eps,
                     uint32_t b, uint32_t s, uint8_t **out, size_t *bytes) {
  return hi_mv_encode(x, n, p, eps, b, s, out, bytes, hi_c_enc);
}
int hire_c_mv_decode(const uint8_t *x, size_t bytes, double request,
                     double **out, size_t *n, size_t *p) {
  return hi_mv_decode(x, bytes, request, out, n, p, hi_c_dec);
}
