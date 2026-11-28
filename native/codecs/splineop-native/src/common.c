#include "internal.h"
sp_options sp_defaults(int variant) {
  sp_options o = {variant, 3, 3, 1., 0.1, 0.1};
  return o;
}
size_t sp_bound(size_t n) { return n > SP_MAX ? 0 : 32 + 26 * (n ? n : 1); }
static double speed(const double *x, int n) {
  double c = (n - 1) * .5, var = ((double)n * n - 1) / 12., sum1 = 0, sum2 = 0;
  for (int i = 0; i < n; i++) {
    double t = i - c;
    sum1 += x[i] * t;
    sum2 += x[i] * (t * t - var);
  }
  return sum1 / (n * var) -
         2 * c * sum2 / (n * ((double)n * n - 1) * ((double)n * n - 4) / 180.);
}
int sp_seed(sp_input *q, const double *seed, const sp_options *o) {
  for (int t = 0; t < q->n; t++)
    for (int j = 0; j < q->states; j++) {
      double offset =
          j ? ((j % 2) ? -1 : 1) * ((j + 1) / 2) * o->state_step : 0;
      q->positions[t * q->states + j] = seed[t] + offset;
    }
  q->ns = 0;
  const int sizes[3] = {8, 16, 32};
  if (q->n >= 3)
    for (int j = 0; j < 3; j++) {
      int n = sizes[j] < q->n ? sizes[j] : q->n;
      if (j && n == (sizes[j - 1] < q->n ? sizes[j - 1] : q->n))
        continue;
      q->init[q->ns++] = speed(seed, n);
    }
  if (!q->ns) {
    q->ns = 1;
    q->init[0] = q->n > 1 ? seed[1] - seed[0] : 0;
  }
  return 0;
}
sp_controls sp_control_defaults(void){sp_controls c={1,NULL,0,NULL,0,NULL,0,256u<<20};return c;}
size_t sp_bound_ex(size_t n){return !n||n>SP_EXTMAX?0:32+26*n;}
size_t sp_work_estimate(size_t n,const sp_options*o){
 if(!o||!n||n>SP_EXTMAX||o->nstates<1||o->nstates>64||o->changepoints<0)return SIZE_MAX;
 size_t layers=o->variant==6?(size_t)o->changepoints+2:1,r=(size_t)o->nstates;
 if(layers>SIZE_MAX/n/r/128)return SIZE_MAX;size_t a=128*layers*n*r,b=512*n+64*n*r+65536;
 return a>SIZE_MAX-b?SIZE_MAX:a+b;
}
int sp_apply_controls(sp_input*q,const sp_options*o,const sp_controls*c){
 if(!c)return 0;
 if(c->data_states){for(int i=0;i<q->n;i++)if(!isfinite(c->data_states[i]))return -1;sp_seed(q,c->data_states,o);}
 if(c->candidates){for(size_t i=0;i<c->candidate_count;i++){if(!isfinite(c->candidates[i]))return -1;q->positions[i]=c->candidates[i];}}
 if(c->initial_speeds){q->ns=(int)c->speed_count;for(int i=0;i<q->ns;i++){if(!isfinite(c->initial_speeds[i]))return -1;q->init[i]=c->initial_speeds[i];}}
 for(size_t i=0;i<(size_t)q->n*q->states;i++)if(!isfinite(q->positions[i]))return -1;
 for(int i=0;i<q->ns;i++)if(!isfinite(q->init[i]))return -1;
 return 0;
}
int sp_prepare(const double*x,size_t n,const sp_options*o,sp_input*q){
 if(!o||!n||n>SP_MAX||o->nstates>SP_STATES||o->changepoints>32)return -1;
 sp_options adjusted=*o;if(adjusted.changepoints>(n>2?(int)n-3:0))adjusted.changepoints=n>2?(int)n-3:0;
 return sp_prepare_ex(x,n,&adjusted,NULL,q);
}
int sp_prepare_ex(const double *x, size_t n, const sp_options *o, const sp_controls *controls, sp_input *q) {
  if (!x || !o || !q || !n || n > SP_EXTMAX || o->variant < 0 || o->variant > 6 ||
      o->nstates < 1 || o->nstates > 64 || !isfinite(o->beta) ||
      o->beta < 0 || !isfinite(o->margin) || o->margin < 0 ||
      !isfinite(o->state_step) || o->state_step < 0 || o->changepoints < 0 ||
      o->changepoints > 65535 || (o->variant==6&&o->changepoints>(n>2?(int)n-3:0)))
    return -1;
  sp_controls defaults=sp_control_defaults();const sp_controls*c=controls?controls:&defaults;
  if((c->normalize!=0&&c->normalize!=1)||
     (c->data_states&&c->candidates)||(c->data_states_count!=0&&!c->data_states)||
     (c->data_states&&(c->data_states_count!=n||o->variant<3||o->variant>5))||
     (c->candidates&&(c->candidate_count!=n*(size_t)o->nstates))||(!c->candidates&&c->candidate_count)||
     (c->initial_speeds?(!c->speed_count||c->speed_count>64):c->speed_count!=0))return -1;
  size_t estimate=sp_work_estimate(n,o);if(estimate==SIZE_MAX||estimate>c->max_work_bytes)return -2;
  memset(q, 0, sizeof(*q));
  q->n = (int)n;
  q->states = o->nstates;
  q->y = (double *)malloc(n * sizeof(double));
  q->positions = (double *)malloc(n * o->nstates * sizeof(double));
  if (!q->y || !q->positions) {
    sp_input_free(q);
    return -2;
  }
  double mean = 0, sd = 0;
  for (size_t i = 0; i < n; i++) {
    if (!isfinite(x[i])) {
      sp_input_free(q);
      return -1;
    }
    if(c->normalize)mean += x[i];
  }
  mean /= n;
  for (size_t i = 0; c->normalize && i < n; i++) {
    double d = x[i] - mean;
    sd += d * d;
  }
  sd = sqrt(sd / n);
  if (sd == 0)
    sd = 1;
  if (!isfinite(mean) || !isfinite(sd)) {
    sp_input_free(q);
    return -1;
  }
  if(!c->normalize){mean=0;sd=1;}
  q->mean = mean;
  q->sd = sd;
  for (size_t i = 0; i < n; i++)
    q->y[i] = (x[i] - mean) / sd;
  int rc=sp_seed(q,q->y,o);if(!rc)rc=sp_apply_controls(q,o,c);if(rc)sp_input_free(q);return rc;
}
void sp_input_free(sp_input *q) {
  free(q->y);
  free(q->positions);
  memset(q, 0, sizeof(*q));
}
static void put32(uint8_t *p, uint32_t v) {
  for (int j = 0; j < 4; j++)
    p[j] = (uint8_t)(v >> (8 * j));
}
static uint32_t get32(const uint8_t *p) {
  uint32_t v = 0;
  for (int j = 0; j < 4; j++)
    v |= (uint32_t)p[j] << (8 * j);
  return v;
}
static void putf(uint8_t *p, double d) {
  uint64_t v;
  memcpy(&v, &d, 8);
  for (int j = 0; j < 8; j++)
    p[j] = (uint8_t)(v >> (8 * j));
}
static double getf(const uint8_t *p) {
  uint64_t v = 0;
  double d;
  for (int j = 0; j < 8; j++)
    v |= (uint64_t)p[j] << (8 * j);
  memcpy(&d, &v, 8);
  return d;
}
int sp_write(const sp_model *m, int variant, uint8_t *out, size_t cap,
             size_t *used) {
  if(!used)return -1;*used=0;
  if(!m||!out||m->n<1||m->n>SP_EXTMAX||m->m<1||m->m>m->n||!m->pieces||!isfinite(m->mean)||!isfinite(m->sd)||m->sd<=0)return -1;
  uint32_t start=0;
  for(int j=0;j<m->m;j++){
    sp_piece a=m->pieces[j];if(a.end>=(uint32_t)m->n||(m->n>1&&a.end<=start)||!isfinite(a.p)||!isfinite(a.v)||!isfinite(a.q))return -1;
    for(uint32_t t=start;t<a.end+(j+1==m->m);t++){double h=t-start,value=(a.p+a.v*h+a.q*h*h)*m->sd+m->mean;if(!isfinite(value))return -1;}
    start=a.end;
  }
  if(start!=(uint32_t)m->n-1)return -1;
  size_t bytes = 32 + 26 * (size_t)m->m;
  if (cap < bytes)
    return -2;
  memcpy(out, "SPO1", 4);
  out[4] = (uint8_t)variant;
  out[5] = 1;
  out[6] = out[7] = 0;
  put32(out + 8, (uint32_t)m->n);
  put32(out + 12, (uint32_t)m->m);
  putf(out + 16, m->mean);
  putf(out + 24, m->sd);
  for (int i = 0; i < m->m; i++) {
    uint8_t *p = out + 32 + 26 * (size_t)i;
    uint32_t end = m->pieces[i].end;
    p[0] = (uint8_t)end;
    p[1] = (uint8_t)(end >> 8);
    putf(p + 2, m->pieces[i].p);
    putf(p + 10, m->pieces[i].v);
    putf(p + 18, m->pieces[i].q);
  }
  *used = bytes;
  return 0;
}
int sp_reconstruct(const sp_model *m, double *out) {
  uint32_t start = 0;
  for (int j = 0; j < m->m; j++) {
    sp_piece s = m->pieces[j];
    for (uint32_t t = start; t < s.end; t++) {
      double h = t - start;
      out[t] = s.p + s.v * h + s.q * h * h;
    }
    if (j == m->m - 1) {
      double h = s.end - start;
      out[s.end] = s.p + s.v * h + s.q * h * h;
    }
    start = s.end;
  }
  return 0;
}
int sp_decode_ex(const uint8_t *p, size_t bytes, double *out, size_t cap, size_t max_values,
            size_t *used) {
  if(!used)return -1;*used=0;
  if (!p || !out || bytes < 32 || memcmp(p, "SPO1", 4) || p[4] > 6 ||
      p[5] != 1 || p[6] || p[7])
    return -1;
  uint32_t n = get32(p + 8), m = get32(p + 12);
  double mean = getf(p + 16), sd = getf(p + 24);
  if (!n || n > SP_EXTMAX || n > max_values || !m || m > n || cap < n ||
      bytes != 32 + 26 * (size_t)m || !isfinite(mean) || !isfinite(sd) ||
      sd <= 0)
    return -1;
  uint32_t start = 0;
  for (uint32_t j = 0; j < m; j++) {
    const uint8_t *r = p + 32 + 26 * (size_t)j;
    uint32_t end = r[0] | ((uint32_t)r[1] << 8);
    double a = getf(r + 2), b = getf(r + 10), c = getf(r + 18);
    if (!isfinite(a) || !isfinite(b) || !isfinite(c) || end >= n ||
        (n > 1 && end <= start) || (n == 1 && (m != 1 || end)))
      return -1;
    if (j + 1 == m && end != n - 1)
      return -1;
    for (uint32_t t = start; t < end; t++) {
      double h = t - start, v = (a + b * h + c * h * h) * sd + mean;
      if (!isfinite(v))
        return -1;
      out[t] = v;
    }
    if (j + 1 == m) {
      double h = end - start, v = (a + b * h + c * h * h) * sd + mean;
      if (!isfinite(v))
        return -1;
      out[end] = v;
    }
    start = end;
  }
  *used = n;
  return 0;
}
int sp_read(const uint8_t*p,size_t b,double*out,size_t cap,size_t*used){return sp_decode_ex(p,b,out,cap,SP_MAX,used);}
int sp_c_decode(const uint8_t *p, size_t bytes, double *out, size_t cap,
                size_t *used) {
  return sp_read(p, bytes, out, cap, used);
}
/* Direct evaluation of the *source* expanded cost, including its index shift.
   A diagnostic oracle, intentionally not the mathematically corrected SSE. */
double sp_cost_reference(const double *y, int s, int t, double p, double q,
                         double v) {
  int n = t - s;
  double nn = n - 1, L = n;
  double s1 = .5 * nn * (nn + 1), s2 = 1. / 6. * nn * (nn + 1) * (2 * nn + 1),
         s3 = 1. / 4. * nn * nn * (nn + 1) * (nn + 1);
  double s4 = 1. / 5. * nn * (nn + 1) * (nn + .5) *
              (nn - (-3 + sqrt(21.)) / 6.) * (nn - (-3 - sqrt(21.)) / 6.);
  double sy = 0, sy2 = 0, sy1 = 0, sy2t = 0;
  int begin = s ? s - 1 : 0, end = t - 1;
  for (int i = begin; i < end; i++) {
    double h = i - s;
    sy += y[i];
    sy2 += y[i] * y[i];
    sy1 += y[i] * h;
    sy2t += y[i] * h * h;
  }
  double a = 2. / (L * L) * (q - p - v * L), cost = a * a * s4 / 4.;
  cost += a * v * s3;
  cost += (a * p + v * v) * s2;
  cost += 2. * v * p * s1;
  cost += p * p * n;
  cost -= a * sy2t;
  cost -= 2. * v * sy1;
  cost -= 2. * p * sy;
  cost += sy2;
  return cost;
}

int sp_store_model(size_t n, size_t columns, int variant, const sp_knot_segment *pieces,
                   size_t count, uint8_t *out, size_t capacity, size_t *written) {
  if (!n || n > SP_EXTMAX || !count || count > n || !columns || columns > UINT16_MAX)
    return -1;
  if (columns == 1) {
    const sp_model model = {(int)n, (int)count, 0., 1., (sp_piece *)pieces, 0.};
    return sp_write(&model, variant, out, capacity, written);
  }
  size_t stride = 2 + 24 * columns, bytes = 16 + stride * count;
  if (capacity < bytes)
    return -2;
  memcpy(out, "SPO2", 4);
  out[4] = (uint8_t)variant;
  out[5] = 0;
  out[6] = (uint8_t)columns;
  out[7] = (uint8_t)(columns >> 8);
  put32(out + 8, (uint32_t)n);
  put32(out + 12, (uint32_t)count);
  uint32_t start = 0;
  for (size_t j = 0; j < count; ++j) {
    uint8_t *record = out + 16 + j * stride;
    const sp_knot_segment *segment = pieces + j * columns;
    uint32_t end = segment->end;
    if (end >= n || (n > 1 && end <= start))
      return -1;
    record[0] = (uint8_t)end;
    record[1] = (uint8_t)(end >> 8);
    for (size_t d = 0; d < columns; ++d) {
      if (!isfinite(segment[d].p) || !isfinite(segment[d].v) || !isfinite(segment[d].q))
        return -1;
      putf(record + 2 + 24 * d, segment[d].p);
      putf(record + 10 + 24 * d, segment[d].v);
      putf(record + 18 + 24 * d, segment[d].q);
    }
    start = end;
  }
  if (start != n - 1)
    return -1;
  *written = bytes;
  return 0;
}

void sp_evaluate_model(size_t columns, const sp_knot_segment *pieces, size_t count, double *out) {
  size_t start = 0;
  for (size_t j = 0; j < count; ++j) {
    const sp_knot_segment *segment = pieces + j * columns;
    size_t end = segment->end;
    for (size_t d = 0; d < columns; ++d) {
      sp_knot_segment s = segment[d];
      for (size_t t = start; t < end + (j + 1 == count); ++t) {
        double h = t - start;
        out[t * columns + d] = s.p + s.v * h + s.q * h * h;
      }
    }
    start = end;
  }
}

int sp_decode_model(const uint8_t *frame, size_t bytes, size_t n, size_t columns, double *out) {
  if (!n || n > SP_EXTMAX || !columns || columns > UINT16_MAX)
    return -1;
  if (columns == 1) {
    size_t written;
    int rc = sp_decode_ex(frame, bytes, out, n, n, &written);
    return !rc && written != n ? -1 : rc;
  }
  if (bytes < 16 || memcmp(frame, "SPO2", 4) || frame[4] > SP_CONSTRAINED || frame[5] ||
      (size_t)(frame[6] | (frame[7] << 8)) != columns || get32(frame + 8) != n)
    return -1;
  size_t count = get32(frame + 12), stride = 2 + 24 * columns;
  if (!count || count > n || bytes != 16 + stride * count)
    return -1;
  size_t start = 0;
  for (size_t j = 0; j < count; ++j) {
    const uint8_t *record = frame + 16 + j * stride;
    size_t end = record[0] | (record[1] << 8);
    if (end >= n || (n > 1 && end <= start) || (j + 1 == count && end != n - 1))
      return -1;
    for (size_t d = 0; d < columns; ++d) {
      double p = getf(record + 2 + 24 * d), v = getf(record + 10 + 24 * d), q = getf(record + 18 + 24 * d);
      for (size_t t = start; t < end + (j + 1 == count); ++t) {
        double h = t - start, sample = p + v * h + q * h * h;
        if (!isfinite(sample))
          return -1;
        out[t * columns + d] = sample;
      }
    }
    start = end;
  }
  return 0;
}
