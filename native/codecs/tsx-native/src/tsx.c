#define _POSIX_C_SOURCE 200809L
#include "internal.h"
#include <time.h>

int tsx_axis_to_seconds(const int64_t *millis, size_t rows, int64_t *seconds) {
  for (size_t i = 0; i < rows; ++i) {
    if (millis[i] == 0 || millis[i] % 1000 != 0)
      return -1;
    seconds[i] = millis[i] / 1000;
  }
  return 0;
}

int tsx_axis_to_milliseconds(const int64_t *seconds, size_t rows, int64_t *millis) {
  for (size_t i = 0; i < rows; ++i) {
    if (seconds[i] < INT64_MIN / 1000 || seconds[i] > INT64_MAX / 1000)
      return -1;
    millis[i] = seconds[i] * 1000;
  }
  return 0;
}

typedef struct {
  uint64_t data[2 * TX_WINDOW];
  unsigned head;
} cache;
static void insert(cache *c, uint64_t v) {
  c->head = c->head ? c->head - 1 : TX_WINDOW - 1;
  c->data[c->head] = c->data[c->head + TX_WINDOW] = v;
}
static void big(uint8_t *out, uint64_t v, unsigned n) {
  for (unsigned i = 0; i < n; i++)
    out[n - 1 - i] = (uint8_t)(v >> (8 * i));
}
static uint64_t readbig(const uint8_t *p, unsigned n) {
  uint64_t v = 0;
  for (unsigned i = 0; i < n; i++)
    v = (v << 8) | p[i];
  return v;
}
static int encode_row(cache *win,const double*x,size_t c,int first,uint8_t*out,size_t cap,size_t *used) {
 size_t p=*used; int rc;
 for(size_t j=0;j<c;j++) {
 if(first){if(cap-p<8)return -2; uint64_t v=tx_load(x+j);big(out+p,v,8);p+=8;insert(win+j,v);continue;}
      uint64_t v = tx_load(x + j);
      uint64_t *buf = win[j].data + win[j].head;
      unsigned best = 0, score = 0, match = TX_WINDOW;
      for (unsigned k = 0; k < TX_WINDOW; k++) {
        uint64_t z = v ^ buf[k];
        if (!z) {
          match = k;
          break;
        }
        unsigned s = (unsigned)(__builtin_clzll(z) + __builtin_ctzll(z));
        if (k == 0 || s > score) {
          score = s;
          best = k;
        }
      }
      if (match < TX_WINDOW) {
        if (p == cap) {
          rc = -2;
          return rc;
        }
        out[p++] = (uint8_t)match;
      } else {
        uint64_t z = v ^ buf[best];
        unsigned l = __builtin_clzll(z) / 8, tr = __builtin_ctzll(z) / 8;
        if (l + tr > 1) {
          unsigned len = 8 - l - tr;
          if (cap - p < len + 2) {
            rc = -2;
            return rc;
          }
          out[p++] = (uint8_t)(best | 128);
          out[p++] = (uint8_t)((tr << 4) | len);
          big(out + p, z >> (tr * 8), len);
          p += len;
        } else {
          if (cap - p < 9) {
            rc = -2;
            return rc;
          }
          out[p++] = 255;
          big(out + p, v, 8);
          p += 8;
        }
      }
      insert(win + j, v);
 } *used=p; return 0;
}
int tsx_decode_values(const uint8_t *in, size_t bytes, double *out, size_t rows, size_t columns) {
  if (!tsx_bound(rows, columns) || bytes / columns < 8) return -3;
  cache *win = (cache *)calloc(columns, sizeof(cache));
  if (!win)
    return -2;
  size_t p = 0;
  int rc = 0;
  for (size_t j = 0; j < columns; j++) {
    uint64_t v = readbig(in + p, 8);
    p += 8;
    tx_store(out + j, v);
    insert(win + j, v);
  }
  for (size_t i = 1; i < rows; i++)
    for (size_t j = 0; j < columns; j++) {
      if (p == bytes) {
        rc = -3;
        goto done;
      }
      unsigned head = in[p++];
      uint64_t v;
      if (head < 128) {
        if (head >= TX_WINDOW) {
          rc = -3;
          goto done;
        }
        v = win[j].data[win[j].head + head];
      } else if (head == 255) {
        if (bytes - p < 8) {
          rc = -3;
          goto done;
        }
        v = readbig(in + p, 8);
        p += 8;
      } else {
        unsigned idx = head & 127;
        if (idx >= TX_WINDOW || p == bytes) {
          rc = -3;
          goto done;
        }
        unsigned info = in[p++], len = info & 15, tr = info >> 4;
        if (!len || len > 6 || tr > 7 || len + tr > 8 || bytes - p < len) {
          rc = -3;
          goto done;
        }
        v = (readbig(in + p, len) << (8 * tr)) ^ win[j].data[win[j].head + idx];
        p += len;
      }
      tx_store(out + i * columns + j, v);
      insert(win + j, v);
    }
  if (p != bytes) {
    rc = -3;
    goto done;
  }
done:
  free(win);
  return rc;
}

int tsx_encode_values(const double *values, size_t rows, size_t columns,
                      uint8_t *out, size_t capacity, size_t *used) {
  *used = 0;
  if (!tsx_bound(rows, columns) || columns > SIZE_MAX / sizeof(cache)) return -1;
  cache *win = calloc(columns, sizeof(*win));
  if (!win) return -2;
  int rc = 0;
  for (size_t i = 0; i < rows && !rc; ++i)
    rc = encode_row(win, values + i * columns, columns, !i, out, capacity, used);
  free(win);
  return rc;
}

int tsx_c_decode(const uint8_t *in, size_t bytes,
                 double *out, int64_t *t, size_t capacity, size_t *nr,
                 size_t *nc) {
  if(nr)*nr=0;
  if(nc)*nc=0;
  if (!out || !nr || !nc)
    return -1;
  tx_frame f;
  int rc = tx_frame_read(in, bytes, capacity, &f);
  if (rc)
    return rc;
  if ((rc = tx_times_read(&f, t)))
    return rc;
  if ((rc = tsx_decode_values(in + f.offset, bytes - f.offset, out, f.n, f.c)))
    return rc;
  *nr = f.n;
  *nc = f.c;
  return 0;
}

/* A context retains compressed bytes, predictor state, and one cache/channel;
   no archive of uncompressed rows. Failed pushes never change logical state. */
struct tsx_encoder {cache *win;size_t c,n,limit,np,ncap;
 uint8_t *numeric;tx_writer tw;int64_t block_timestamp,prev,delta;int closed;};
static int reserve(uint8_t **p,size_t *cap,size_t need){
 if(need<=*cap)return 0;size_t nc=*cap?*cap:256;
 while(nc<need){if(nc>SIZE_MAX/2){nc=need;break;}nc*=2;}
 void*q=realloc(*p,nc);if(!q)return -2;*p=q;*cap=nc;return 0;
}
int tsx_encoder_create(size_t c, int64_t block_timestamp,
                       size_t max_rows, tsx_encoder **out){
 if(!out)return -1;*out=NULL;
 if(!tsx_bound(max_rows,c)||c>SIZE_MAX/sizeof(cache))return -1;
 tsx_encoder *e=calloc(1,sizeof(*e));if(!e)return -2;
 e->win=calloc(c,sizeof(cache));if(!e->win){free(e);return -2;}
 e->c=c;e->block_timestamp=block_timestamp;e->limit=max_rows;*out=e;return 0;
}
int tsx_encoder_add_value(tsx_encoder*e,int64_t timestamp,const double*row,size_t columns){
 if(!e||!row||columns!=e->c||e->closed||e->n==e->limit)return -1;
 uint64_t z=0;int64_t delta=0;
 {
  if(!timestamp)return -1;
  if(e->n){
   if((e->prev<0&&timestamp>INT64_MAX+e->prev)||(e->prev>0&&timestamp<INT64_MIN+e->prev))return -4;
   delta=timestamp-e->prev;
   if((e->delta<0&&delta>INT64_MAX+e->delta)||(e->delta>0&&delta<INT64_MIN+e->delta))return -4;
   int64_t dd=delta-e->delta;z=((uint64_t)dd<<1)^(uint64_t)-(dd<0);if(z>=UINT32_MAX)return -4;
  } else {
   uint64_t first_delta = (uint64_t)timestamp - (uint64_t)e->block_timestamp;
   if (timestamp < e->block_timestamp || first_delta > UINT32_MAX || first_delta == TX_FIRST_DELTA_END)
    return -4;
   delta = (int64_t)first_delta;
  }
 }
 if(e->c>(SIZE_MAX-e->np)/9)return -2;
 int rc=reserve(&e->numeric,&e->ncap,e->np+e->c*9);if(rc)return rc;
 {
  rc=reserve(&e->tw.out,&e->tw.cap,((e->tw.bits+96+133+63)/64)*8);if(rc)return rc;
  if(!e->n){tx_bits_put(&e->tw,(uint64_t)e->block_timestamp,64);tx_bits_put(&e->tw,(uint64_t)delta,32);}
  else if(!z)tx_bits_put(&e->tw,0,1);
  else {unsigned len=z<128?7:z<512?9:z<4096?12:32;unsigned pre=len==7?2:len==9?3:4;
   tx_bits_put(&e->tw,len==7?2:len==9?6:len==12?14:15,pre);tx_bits_put(&e->tw,z,len);}
  e->prev=timestamp;e->delta=delta;
 }
 rc=encode_row(e->win,row,e->c,!e->n,e->numeric,e->ncap,&e->np);
 if(!rc)e->n++;return rc;
}
size_t tsx_encoder_rows(const tsx_encoder*e){return e?e->n:0;}
int tsx_encoder_finish(tsx_encoder*e,uint8_t*out,size_t capacity,size_t*used){
 if(used)*used=0;if(!e||!used||!out||!e->n)return -1;
 size_t bits=e->tw.bits+133,words=(bits+63)/64,head=40+8*words;
 if(head>capacity||e->np>capacity-head)return -2;
 tx_put64(out,e->n);tx_put64(out+8,e->c);
 {
  /* Finalize a copy, permitting repeat finish and capacity retries. */
  tx_writer w={out+40,capacity-40,e->tw.bits};memcpy(w.out,e->tw.out,((w.bits+63)/64)*8);
  tx_bits_put(&w,15,4);tx_bits_put(&w,UINT64_MAX,64);tx_bits_put(&w,UINT64_MAX,64);tx_bits_put(&w,0,1);
  if(bits%64)tx_put64(w.out+bits/64*8,tx_get64(w.out+bits/64*8)>>(64-bits%64));
  tx_put64(out+16,words);tx_put64(out+24,e->np);tx_put64(out+32,bits);
 }
 memcpy(out+head,e->numeric,e->np);*used=head+e->np;e->closed=1;return 0;
}
void tsx_encoder_free(tsx_encoder*e){if(e){free(e->win);free(e->numeric);free(e->tw.out);free(e);}}
static uint64_t elapsed_ns(struct timespec start, struct timespec end) {
    return (uint64_t)(end.tv_sec - start.tv_sec) * UINT64_C(1000000000) + (uint64_t)(end.tv_nsec - start.tv_nsec);
}

static int encode_window(const double *values, const int64_t *times, size_t rows, size_t columns,
                         int64_t block_timestamp,
                         uint8_t *out, size_t capacity, size_t *used, tsx_online_timings *timings) {
    if (used) *used = 0;
    if (!used || !out || !values || !times) return -1;
    tsx_encoder *encoder = NULL;
    int status = tsx_encoder_create(columns, block_timestamp, rows, &encoder);
    if (status) return status;
    struct timespec start, appended, finished;
    if (timings) clock_gettime(CLOCK_MONOTONIC, &start);
    for (size_t i = 0; !status && i < rows; ++i)
        status = tsx_encoder_add_value(encoder, times[i], values + i * columns, columns);
    if (timings) clock_gettime(CLOCK_MONOTONIC, &appended);
    if (!status) status = tsx_encoder_finish(encoder, out, capacity, used);
    if (timings) {
        clock_gettime(CLOCK_MONOTONIC, &finished);
        timings->append_ns = elapsed_ns(start, appended);
        timings->finish_ns = elapsed_ns(appended, finished);
    }
    tsx_encoder_free(encoder);
    return status;
}

int tsx_c_encode(const double *values, const int64_t *times, size_t rows, size_t columns,
                 int64_t block_timestamp,
                 uint8_t *out, size_t capacity, size_t *used) {
    return encode_window(values, times, rows, columns, block_timestamp, out, capacity, used, NULL);
}

int tsx_encode_online(const double *values, const int64_t *times, size_t rows, size_t columns,
                      int64_t block_timestamp,
                      uint8_t *out, size_t capacity, size_t *used, tsx_online_timings *timings) {
    return encode_window(values, times, rows, columns, block_timestamp, out, capacity, used, timings);
}
