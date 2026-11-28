#include "internal.h"
/* Explicit little-endian wire format; no machine structs are serialized. */
static void u32put(uint8_t *p, uint32_t v) {
  for (int i = 0; i < 4; i++)
    p[i] = (uint8_t)(v >> (8 * i));
}
static uint32_t u32get(const uint8_t *p) {
  uint32_t v = 0;
  for (int i = 0; i < 4; i++)
    v |= (uint32_t)p[i] << (8 * i);
  return v;
}
static void fput(uint8_t *p, double d) {
  uint64_t v;
  memcpy(&v, &d, 8);
  for (int i = 0; i < 8; i++)
    p[i] = (uint8_t)(v >> (8 * i));
}
static double fget(const uint8_t *p) {
  uint64_t v = 0;
  double d;
  for (int i = 0; i < 8; i++)
    v |= (uint64_t)p[i] << (8 * i);
  memcpy(&d, &v, 8);
  return d;
}
static int width(uint32_t k) {
  int b = 0;
  for (uint32_t v = k ? k - 1 : 0; v; v >>= 1)
    b++;
  return b;
}
size_t af_bound(size_t n) { return 128 + 18 * n; }
static unsigned storage(unsigned b) {return b<=8?1:b<=16?2:b<=32?4:8;}
static void iput(uint8_t *p, int64_t v, unsigned bytes) {
  uint64_t u=(uint64_t)v;
  for(unsigned j=0;j<bytes;j++)p[j]=(uint8_t)(u>>(8*j));
}
static double iget(const uint8_t *p,unsigned bytes) {
  uint64_t u=0;
  for(unsigned j=0;j<bytes;j++)u|=(uint64_t)p[j]<<(8*j);
  /* Avoid implementation-defined unsigned-to-signed overflow. */
  if (u & ((uint64_t)1<<(8*bytes-1))) {
    uint64_t mask=bytes==8?UINT64_MAX:(((uint64_t)1<<(8*bytes))-1);
    return -(double)((~u)&mask)-1;
  }
  return (double)u;
}
int af_write(const Model *q, uint8_t *out, size_t cap, size_t *used) {
  unsigned lb=q->length_bits?q->length_bits:8, ib=q->increment_bits?q->increment_bits:16;
  unsigned ls=storage(lb),is=storage(ib);
  int b = width(q->k);
  size_t codes = ((size_t)q->m * b + 7) / 8;
  size_t bytes =
      44 + (q->alg == 2 && q->k ? 32 + (ls+is) * (size_t)q->k : 16 * (size_t)q->k) +
      codes;
  if (cap < bytes)
    return -2;
  memset(out, 0, bytes);
  const char *magic = q->alg == 2 ? "QAF1" :
                      lb == 8 && ib == 16 && q->k <= q->m ? "ABF1" : "ABF2";
  memcpy(out, magic, 4);
  out[4] = (uint8_t)q->alg;
  out[5] = (uint8_t)b;
  out[6] = (uint8_t)lb;
  out[7] = (uint8_t)ib;
  u32put(out + 8, q->n);
  u32put(out + 12, q->m);
  u32put(out + 16, q->k);
  fput(out + 20, q->mean);
  fput(out + 28, q->sd);
  fput(out + 36, q->start);
  size_t pos = 44;
  if (q->alg == 2 && q->k) {
    double scale[2], zero[2];
    for (int d = 0; d < 2; d++) {
      double lo = d ? q->centers[0].inc : q->centers[0].length, hi = lo;
      for (uint32_t j = 1; j < q->k; j++) {
        double v = d ? q->centers[j].inc : q->centers[j].length;
        if (v < lo)
          lo = v;
        if (v > hi)
          hi = v;
      }
      if (hi == lo)
        hi = lo + 1e-12;
      double qm = -ldexp(1, (int)(d?ib:lb)-1), qx = ldexp(1,(int)(d?ib:lb)-1)-1;
      scale[d] = (hi - lo) / (qx - qm);
      zero[d] = (lo * qx - hi * qm) / (qx - qm);
      /* Extreme constant magnitudes can make hi+eps==hi. */
      if (scale[d] == 0) {
        scale[d] = 1e-12;
        zero[d] = lo;
      }
      if (!isfinite(scale[d]) || scale[d]<=0 || !isfinite(zero[d])) return -1;
      fput(out + pos, scale[d]);
      fput(out + pos + 8, zero[d]);
      pos += 16;
    }
    for (uint32_t j = 0; j < q->k; j++) {
      for (int d=0;d<2;d++) {
        unsigned bits=d?ib:lb,bytes=d?is:ls;
        double value=d?q->centers[j].inc:q->centers[j].length;
        long double low=-ldexpl(1,(int)bits-1), high=ldexpl(1,(int)bits-1)-1;
        double rounded=nearbyint((value-zero[d])/scale[d]);
        if (!isfinite(rounded)) return -1;
        int64_t quant;
        if ((long double)rounded <= low) quant=bits==64?INT64_MIN:(int64_t)low;
        else if ((long double)rounded >= high) quant=bits==64?INT64_MAX:(int64_t)high;
        else quant=(int64_t)rounded;
        iput(out+pos,quant,bytes);pos+=bytes;
      }
    }
  } else
    for (uint32_t j = 0; j < q->k; j++) {
      fput(out + pos, q->centers[j].length);
      fput(out + pos + 8, q->centers[j].inc);
      pos += 16;
    }
  size_t bit = 0;
  for (uint32_t j = 0; j < q->m; j++)
    for (int t = 0; t < b; t++, bit++)
      if ((q->labels[j] >> t) & 1)
        out[pos + bit / 8] |= (uint8_t)(1u << (bit % 8));
  *used = bytes;
  return 0;
}
int af_decode(const uint8_t *p, size_t bytes, double **out, size_t *used, af_scaling *scaling) {
  if (!p || !out || !used || !scaling || bytes < 44 || p[4] > 2 ||
      !p[6] || p[6] > 64 || !p[7] || p[7] > 64)
    return -1;
  int abf1 = memcmp(p, "ABF1", 4) == 0;
  if (p[4] == 2 ? memcmp(p, "QAF1", 4) != 0 :
      (abf1 ? p[6] != 8 || p[7] != 16 : memcmp(p, "ABF2", 4) != 0))
    return -1;
  uint32_t n = u32get(p + 8), m = u32get(p + 12), k = u32get(p + 16);
  int alg = p[4], b = p[5];
  unsigned ls=storage(p[6]), is=storage(p[7]);
  if (!n || n > AF_MAX || m >= n || k > AF_MAX || (abf1 && k>m) || (m && !k) ||
      (!m && n != 1) || b != width(k))
    return -1;
  size_t need = 44 + (alg == 2 && k ? 32 + (ls+is) * (size_t)k : 16 * (size_t)k) +
                ((size_t)m * b + 7) / 8;
  if (need != bytes)
    return -1;
  double mean = fget(p + 20), sd = fget(p + 28), start = fget(p + 36);
  if (!isfinite(mean) || !isfinite(sd) || sd <= 0 || (alg == 2 ? isinf(start) : !isfinite(start)))
    return -1;
  Piece *c = (Piece *)malloc((k ? k : 1) * sizeof(Piece));
  Piece *pcs = (Piece *)malloc((m ? m : 1) * sizeof(Piece));
  double *raw = NULL;
  int status = -1;
  size_t pos = 44;
  if (!c || !pcs) {
    status = -2;
    goto done;
  }
  if (alg == 2 && k) {
    double sl = fget(p + pos), zl = fget(p + pos + 8), si = fget(p + pos + 16),
           zi = fget(p + pos + 24);
    pos += 32;
    if (!isfinite(sl) || !isfinite(zl) || !isfinite(si) || !isfinite(zi) ||
        sl <= 0 || si <= 0)
      goto done;
    for (uint32_t j = 0; j < k; j++) {
      double a=iget(p+pos,ls);pos+=ls;
      double v=iget(p+pos,is);pos+=is;
      if (a < -ldexp(1,p[6]-1) || a > ldexp(1,p[6]-1)-1 ||
          v < -ldexp(1,p[7]-1) || v > ldexp(1,p[7]-1)-1) goto done;
      c[j].length = sl * a + zl;
      c[j].inc = si * v + zi;
    }
  } else
    for (uint32_t j = 0; j < k; j++) {
      c[j].length = fget(p + pos);
      c[j].inc = fget(p + pos + 8);
      pos += 16;
    }
  for (uint32_t j = 0; j < k; j++)
    if (!isfinite(c[j].length) || !isfinite(c[j].inc) || c[j].length < 0.5 ||
        c[j].length > AF_MAX)
      goto done;
  size_t bit = 0;
  for (uint32_t j = 0; j < m; j++) {
    uint32_t label = 0;
    for (int t = 0; t < b; t++, bit++)
      label |= (uint32_t)((p[pos + bit / 8] >> (bit % 8)) & 1) << t;
    if (label >= k)
      goto done;
    pcs[j] = c[label];
  }
  if (alg == 1) {
    double total = 0, prev = 0;
    for (uint32_t j = 0; j < m; j++) {
      total += pcs[j].length;
      double end = floor(total + 0.5);
      pcs[j].length = end - prev;
      prev = end;
    }
  } else if (m) {
    for (uint32_t j = 0; j + 1 < m; j++) {
      double corr = nearbyint(pcs[j].length) - pcs[j].length;
      pcs[j].length = nearbyint(pcs[j].length + corr);
      pcs[j + 1].length -= corr;
      if (pcs[j].length == 0) {
        pcs[j].length = 1;
        pcs[j + 1].length -= 1;
      }
    }
    pcs[m - 1].length = nearbyint(pcs[m - 1].length);
  }
  size_t count = 1;
  for (uint32_t j = 0; j < m; j++) {
    if (alg != 1 && pcs[j].length <= 0) continue;
    if (pcs[j].length < 1 || pcs[j].length > AF_MAX)
      goto done;
    count += (size_t)pcs[j].length;
  }
  if (count > AF_MAX * AF_MAX)
    goto done;
  raw = malloc(count * sizeof(*raw));
  if (!raw) {
    status = -2;
    goto done;
  }
  raw[0] = start;
  double endpoint = start;
  size_t at = 1;
  for (uint32_t j = 0; j < m; j++) {
    if (pcs[j].length <= 0) continue;
    double inc = pcs[j].inc;
    size_t l = (size_t)pcs[j].length;
    if (alg == 1) {
      double step = inc / (double)l;
      for (size_t t = 1; t <= l; t++)
        raw[at++] = endpoint + (double)t * step;
      endpoint += inc;
    } else {
      double base = raw[at - 1];
      for (size_t t = 1; t <= l; t++)
        raw[at++] = base + ((double)t / (double)l) * inc;
    }
  }
  *scaling = (af_scaling){mean, sd};
  *out = raw;
  raw = NULL;
  *used = count;
  status = 0;
done:
  free(raw);
  free(c);
  free(pcs);
  return status;
}
void af_values_free(double *out) { free(out); }
/* NumPy 1.24.3 indexed quicksort compatibility, adapted under its BSD license.
   Use integer offsets to avoid creating pointers before an array. */
#define SWAP(a, b)                                                             \
  do {                                                                         \
    int tmp = (a);                                                             \
    (a) = (b);                                                                 \
    (b) = tmp;                                                                 \
  } while (0)
static void heap(const double *v, int *a, int n) {
  for (int l = n / 2; l > 0; l--) {
    int t = a[l - 1], i = l, j = l * 2;
    while (j <= n) {
      if (j < n && v[a[j - 1]] < v[a[j]])
        j++;
      if (v[t] < v[a[j - 1]]) {
        a[i - 1] = a[j - 1];
        i = j;
        j *= 2;
      } else
        break;
    }
    a[i - 1] = t;
  }
  while (n > 1) {
    int t = a[n - 1];
    a[n - 1] = a[0];
    n--;
    int i = 1, j = 2;
    while (j <= n) {
      if (j < n && v[a[j - 1]] < v[a[j]])
        j++;
      if (v[t] < v[a[j - 1]]) {
        a[i - 1] = a[j - 1];
        i = j;
        j *= 2;
      } else
        break;
    }
    a[i - 1] = t;
  }
}
void af_argsort(const double *v, int *a, int n) {
  if (n < 2)
    return;
  int ls[128], rs[128], ds[128], sp = 0, l = 0, r = n - 1, depth = 0;
  for (int t = n; t > 1; t >>= 1)
    depth += 2;
  for (;;) {
    if (depth < 0) {
      heap(v, a + l, r - l + 1);
      goto pop;
    }
    while (r - l > 15) {
      int mid = l + (r - l) / 2;
      if (v[a[mid]] < v[a[l]])
        SWAP(a[mid], a[l]);
      if (v[a[r]] < v[a[mid]])
        SWAP(a[r], a[mid]);
      if (v[a[mid]] < v[a[l]])
        SWAP(a[mid], a[l]);
      double pivot = v[a[mid]];
      int i = l, j = r - 1;
      SWAP(a[mid], a[j]);
      for (;;) {
        do {
          i++;
        } while (v[a[i]] < pivot);
        do {
          j--;
        } while (pivot < v[a[j]]);
        if (i >= j)
          break;
        SWAP(a[i], a[j]);
      }
      SWAP(a[i], a[r - 1]);
      depth--;
      if (i - l < r - i) {
        ls[sp] = i + 1;
        rs[sp] = r;
        r = i - 1;
      } else {
        ls[sp] = l;
        rs[sp] = i - 1;
        l = i + 1;
      }
      ds[sp++] = depth;
    }
    for (int i = l + 1; i <= r; i++) {
      int vi = a[i], j = i;
      while (j > l && v[vi] < v[a[j - 1]]) {
        a[j] = a[j - 1];
        j--;
      }
      a[j] = vi;
    }
  pop:
    if (!sp)
      break;
    sp--;
    l = ls[sp];
    r = rs[sp];
    depth = ds[sp];
  }
}
#undef SWAP
/* Pairwise summation order used by NumPy's binary64 reduction. Reduces
   cancellation and keeps normalization close to the source implementation. */
double af_sum(const double *x, size_t n) {
  if (n < 8) {
    double r = -0.0;
    for (size_t j = 0; j < n; j++)
      r += x[j];
    return r;
  }
  if (n <= 128) {
    double r[8];
    for (int j = 0; j < 8; j++)
      r[j] = x[j];
    size_t i = 8;
    for (; i < n - n % 8; i += 8)
      for (int j = 0; j < 8; j++)
        r[j] += x[i + j];
    double v =
        ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    for (; i < n; i++)
      v += x[i];
    return v;
  }
  size_t m = n / 2;
  m -= m % 8;
  return af_sum(x, m) + af_sum(x + m, n - m);
}

size_t af_patched_bound(size_t n) {
    return n && n <= AF_MAX ? 8 + af_bound(n) + 16*n : 0;
}

int af_write_patches(const Model *q, const double *y, const size_t *lengths,
                     uint8_t *out, size_t cap, size_t *used) {
    if (cap < 8) return -2;
    size_t abf;
    int status = af_write(q, out+8, cap-8, &abf);
    if (status) return status;
    size_t *offsets = calloc((size_t)q->k+1, sizeof(*offsets));
    size_t *counts = calloc(q->k ? q->k : 1, sizeof(*counts));
    double *sums = NULL;
    status = -2;
    if (!offsets || !counts) goto done;
    for (size_t k = 0; k < q->k; ++k) {
        size_t plen = (size_t)nearbyint(q->centers[k].length);
        if (!plen || plen > AF_MAX) { status = -1; goto done; }
        offsets[k+1] = offsets[k] + plen+1;
    }
    size_t entries = offsets[q->k];
    if (entries > (cap-8-abf)/8) goto done;
    sums = calloc(entries ? entries : 1, sizeof(*sums));
    if (!sums) goto done;
    size_t at = 0;
    for (size_t j = 0; j < q->m; ++j) {
        size_t label = q->labels[j], len = lengths[j];
        if (label >= q->k || !len || at+len >= q->n) { status = -1; goto done; }
        size_t plen = offsets[label+1]-offsets[label]-1;
        double shift = (y[at+len]-y[at]-q->centers[label].inc)/2;
        for (size_t t = 0; t <= plen; ++t) {
            double pos = (double)t/(double)plen * (double)len;
            size_t a = (size_t)pos, b = a < len ? a+1 : a;
            double v0 = y[at+a]-shift-y[at], v1 = y[at+b]-shift-y[at];
            sums[offsets[label]+t] += v0 + (pos-(double)a)*(v1-v0);
        }
        ++counts[label];
        at += len;
    }
    if (at+1 != q->n) { status = -1; goto done; }
    for (size_t k = 0; k < q->k; ++k) {
        if (!counts[k]) { status = -1; goto done; }
        for (size_t t = offsets[k]; t < offsets[k+1]; ++t)
            fput(out+8+abf+8*t, sums[t]/(double)counts[k]);
    }
    memcpy(out,"ABP1",4); u32put(out+4,(uint32_t)abf);
    *used = 8+abf+entries*8;
    status = 0;
done:
    free(offsets); free(counts); free(sums);
    return status;
}

int af_decode_patches(const uint8_t *wire, size_t bytes, double *out, size_t cap, size_t *used,
                      af_scaling *scaling) {
    if (used) *used = 0;
    if (!wire || !out || !used || bytes < 52 || memcmp(wire,"ABP1",4)) return -1;
    size_t abf = u32get(wire+4);
    if (abf < 44 || abf > bytes-8) return -1;
    const uint8_t *p = wire+8;
    if ((memcmp(p,"ABF1",4) && memcmp(p,"ABF2",4)) || p[4]>1) return -1;
    size_t n = u32get(p+8), m = u32get(p+12), k = u32get(p+16);
    unsigned bits = p[5];
    if (!n || n>AF_MAX || m>=n || k>m || (m&&!k) || (!m&&n!=1) ||
        bits!=(unsigned)width((uint32_t)k) || abf!=44+16*k+(m*bits+7)/8) return -1;
    double mean=fget(p+20), sd=fget(p+28), base=fget(p+36);
    if (!isfinite(mean) || !isfinite(sd) || sd<=0 || !isfinite(base) || !cap) return -1;
    size_t *offsets=calloc(k+1,sizeof(*offsets));
    if (!offsets) return -2;
    int status=-1;
    for (size_t j=0;j<k;++j) {
        double length=fget(p+44+16*j);
        if (!isfinite(length) || length<1 || length>AF_MAX) goto done;
        offsets[j+1]=offsets[j]+(size_t)nearbyint(length)+1;
    }
    if (offsets[k]!=(bytes-8-abf)/8 || (bytes-8-abf)%8) goto done;
    const uint8_t *dict=p+abf,*symbols=p+44+16*k;
    out[0]=base;
    size_t pos=1,bit=0;
    for (size_t j=0;j<m;++j) {
        uint32_t label=0;
        for (unsigned h=0;h<bits;++h,++bit) label|=(uint32_t)((symbols[bit/8]>>(bit%8))&1)<<h;
        if (label>=k) goto done;
        size_t start=offsets[label],stop=offsets[label+1];
        if (stop-start-1>cap-pos) { status=-2; goto done; }
        double shift=fget(dict+8*start)-base;
        for (size_t t=start+1;t<stop;++t) {
            base=fget(dict+8*t)-shift;
            out[pos++]=base;
            if (!isfinite(out[pos-1])) goto done;
        }
    }
    *scaling = (af_scaling){mean, sd};
    *used=pos; status=0;
done:
    free(offsets);
    return status;
}

/* QABBA uses little-endian 8- or 16-bit symbol IDs for byte compression. */
static size_t qabba_header(const uint8_t *p, size_t bytes, size_t *m, size_t *k, unsigned *bits) {
    if (bytes < 44 || memcmp(p, "QAF1", 4) || p[4]!=2 ||
        !p[6] || p[6]>64 || !p[7] || p[7]>64) return 0;
    size_t n=u32get(p+8); *m=u32get(p+12); *k=u32get(p+16); *bits=p[5];
    if (!n || n>AF_MAX || *m>=n || *k>AF_MAX || (*m&&!*k) || *bits!=(unsigned)width((uint32_t)*k)) return 0;
    size_t size=44+(*k ? 32+(storage(p[6])+storage(p[7]))*(*k) : 0);
    return size<=bytes ? size : 0;
}
int af_qabba_symbol_ids(const uint8_t *frame,size_t bytes,uint8_t *out,size_t cap,size_t *used,size_t *head) {
    size_t m,k; unsigned bits;
    size_t h=qabba_header(frame,bytes,&m,&k,&bits);
    if (!h || bytes!=h+(m*bits+7)/8) return -1;
    size_t stride=k<=256?1:2;
    if (cap<m*stride) return -1;
    size_t bit=0;
    for (size_t i=0;i<m;++i) {
        uint32_t label=0;
        for (unsigned j=0;j<bits;++j,++bit) label|=(uint32_t)((frame[h+bit/8]>>(bit%8))&1)<<j;
        if (label>=k) return -1;
        out[i*stride]=(uint8_t)label;
        if (stride==2) out[i*stride+1]=(uint8_t)(label>>8);
    }
    *used=m*stride; *head=h; return 0;
}
int af_qabba_symbol_restore(const uint8_t *header,size_t bytes,const uint8_t *raw,size_t n,
                           uint8_t *out,size_t cap,size_t *used) {
    size_t m,k; unsigned bits;
    size_t h=qabba_header(header,bytes,&m,&k,&bits);
    if (!h || h!=bytes || cap<h+(m*bits+7)/8) return -1;
    size_t stride=k<=256?1:2;
    if (n!=m*stride) return -1;
    memcpy(out,header,h); memset(out+h,0,(m*bits+7)/8);
    size_t bit=0;
    for (size_t i=0;i<m;++i) {
        uint32_t label=raw[i*stride];
        if (stride==2) label|=(uint32_t)raw[i*stride+1]<<8;
        if (label>=k) return -1;
        for (unsigned j=0;j<bits;++j,++bit) out[h+bit/8]|=(uint8_t)(((label>>j)&1)<<(bit%8));
    }
    *used=h+(m*bits+7)/8; return 0;
}
