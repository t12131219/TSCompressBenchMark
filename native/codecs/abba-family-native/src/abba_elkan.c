/* Dense binary64 k-means for ABBA's scikit-learn 0.21.3 digitizer.
 * Elkan update follows the BSD-licensed implementation by Andreas Mueller. */
#include "internal.h"
#include "random_state.h"

static Piece subtract(Piece a, Piece b) {
  return (Piece){a.length - b.length, a.inc - b.inc};
}

static double norm2(Piece a) {
  return a.length*a.length + a.inc*a.inc;
}

static double distance(Piece a, Piece b) {
  return sqrt(norm2(subtract(a,b)));
}

double af_abba_variance(double *v, size_t n) {
  double mean=af_sum(v,n)/n;
  for(size_t i=0;i<n;i++) {
    double d=v[i]-mean;
    v[i]=d*d;
  }
  return af_sum(v,n)/n;
}

static double seed_distance(Piece center, Piece x, double cn, double xn, int matrix) {
  double product=matrix ? fma(center.inc,x.inc,center.length*x.length)
                        : center.length*x.length+center.inc*x.inc;
  return fmax(0,(-2*product+cn)+xn);
}

static void initialize(const Piece *x, size_t n, Piece *c, size_t k, RandomState *rng) {
  double norms[AF_MAX], closest[AF_MAX], cdf[AF_MAX], trial[AF_MAX], best[AF_MAX];
  for(size_t i=0;i<n;i++) norms[i]=norm2(x[i]);
  size_t first=n==1 ? 0 : random_interval(rng,(uint32_t)n-1);
  c[0]=x[first];
  for(size_t i=0;i<n;i++) closest[i]=seed_distance(c[0],x[i],norms[first],norms[i],0);
  double potential=af_sum(closest,n);
  unsigned trials=2+(unsigned)log((double)k);
  for(size_t h=1;h<k;h++) {
    double total=0, least=INFINITY;
    size_t selected=0;
    for(size_t i=0;i<n;i++) cdf[i]=total+=closest[i];
    for(unsigned t=0;t<trials;t++) {
      double draw=random_unit(rng)*potential;
      size_t lo=0,hi=n-1;
      while(lo<hi) {
        size_t mid=lo+(hi-lo)/2;
        if(cdf[mid]<draw) lo=mid+1; else hi=mid;
      }
      for(size_t i=0;i<n;i++)
        trial[i]=fmin(closest[i],seed_distance(x[lo],x[i],norms[lo],norms[i],1));
      double cost=af_sum(trial,n);
      if(cost<least) {least=cost;selected=lo;memcpy(best,trial,n*sizeof(*best));}
    }
    c[h]=x[selected];
    potential=least;
    memcpy(closest,best,n*sizeof(*closest));
  }
}

static void initialize_bounds(const Piece *x, size_t n, const Piece *c, size_t k,
                              const double *half, uint32_t *labels, double *lower, double *upper) {
  for(size_t i=0;i<n;i++) {
    size_t label=0;
    double closest=lower[i*k]=distance(x[i],c[0]);
    for(size_t h=1;h<k;h++) if(closest>half[label*k+h]) {
      double d=lower[i*k+h]=distance(x[i],c[h]);
      if(d<closest) {closest=d;label=h;}
    }
    labels[i]=(uint32_t)label;
    upper[i]=closest;
  }
}

static void center_distances(const Piece *c, size_t k, double *half, double *next) {
  for(size_t h=0;h<k;h++) {
    next[h]=INFINITY;
    for(size_t j=0;j<k;j++) {
      double d=h==j ? 0 : sqrt(seed_distance(c[h],c[j],norm2(c[h]),norm2(c[j]),1))/2;
      half[h*k+j]=d;
      if(h!=j && d<next[h]) next[h]=d;
    }
  }
}

static void update_centers(const Piece *x, size_t n, size_t k, const uint32_t *labels,
                           const double *upper, Piece *out) {
  size_t counts[AF_MAX]={0};
  memset(out,0,k*sizeof(*out));
  for(size_t i=0;i<n;i++) counts[labels[i]]++;
  int order[AF_MAX];
  size_t first_empty=0;
  while(first_empty<k && counts[first_empty]) first_empty++;
  if(first_empty<k) {
    for(size_t i=0;i<n;i++) order[i]=(int)i;
    af_argsort(upper,order,(int)n);
    size_t far=n;
    for(size_t h=first_empty;h<k;h++) if(!counts[h]) {
      out[h]=x[order[--far]];
      counts[h]=1;
    }
  }
  for(size_t i=0;i<n;i++) {
    out[labels[i]].length+=x[i].length;
    out[labels[i]].inc+=x[i].inc;
  }
  for(size_t h=0;h<k;h++) {
    out[h].length/=counts[h];
    out[h].inc/=counts[h];
  }
}

static void refine(const Piece *x, size_t n, Piece *c, size_t k, uint32_t *labels,
                   double *half, double *lower, unsigned iterations) {
  double upper[AF_MAX], next[AF_MAX], shift[AF_MAX];
  Piece updated[AF_MAX];
  center_distances(c,k,half,next);
  memset(lower,0,n*k*sizeof(*lower));
  initialize_bounds(x,n,c,k,half,labels,lower,upper);
  for(unsigned iter=0;iter<iterations;iter++) {
    for(size_t i=0;i<n;i++) {
      double u=upper[i], *lo=lower+i*k;
      size_t label=labels[i];
      if(next[label]>=u) continue;
      int tight=iter==0;
      for(size_t h=0;h<k;h++) if(h!=label && u>lo[h] && u>half[h*k+label]) {
        if(!tight) {
          u=lo[label]=distance(x[i],c[label]);
          tight=1;
        }
        if(u>lo[h] || u>half[label*k+h]) {
          double d=lo[h]=distance(x[i],c[h]);
          if(d<u) {u=d;label=h;}
        }
      }
      labels[i]=(uint32_t)label;
      upper[i]=u;
    }
    update_centers(x,n,k,labels,upper,updated);
    int moved=0;
    for(size_t h=0;h<k;h++) {
      shift[h]=distance(c[h],updated[h]);
      moved |= shift[h]>0;
    }
    memcpy(c,updated,k*sizeof(*c));
    if(!moved) return;
    center_distances(c,k,half,next);
    if(iter+1==iterations) {
      initialize_bounds(x,n,c,k,half,labels,lower,upper);
    } else {
      for(size_t i=0;i<n;i++) {
        upper[i]+=shift[labels[i]];
        for(size_t h=0;h<k;h++) lower[i*k+h]=fmax(0,lower[i*k+h]-shift[h]);
      }
    }
  }
}

int af_abba_elkan(const Piece *input, size_t n, size_t k, const af_train_options *t,
                  Piece *centers, uint32_t *labels, int one_axis) {
  Piece x[AF_MAX], c[AF_MAX], mean={0,0};
  double residual[2*AF_MAX];
  uint32_t ids[AF_MAX];
  if(one_axis) {
    for(size_t i=0;i<n;i++) residual[i]=input[i].length;
    mean.length=af_sum(residual,n);
    for(size_t i=0;i<n;i++) residual[i]=input[i].inc;
    mean.inc=af_sum(residual,n);
  } else {
    for(size_t i=0;i<n;i++) {mean.length+=input[i].length;mean.inc+=input[i].inc;}
  }
  mean.length/=n; mean.inc/=n;
  for(size_t i=0;i<n;i++) x[i]=subtract(input[i],mean);
  if(k==1) {
    double upper[AF_MAX]={0};
    memset(labels,0,n*sizeof(*labels));
    update_centers(x,n,1,labels,upper,centers);
  } else {
    double *half=malloc(k*k*sizeof(*half)), *lower=malloc(n*k*sizeof(*lower));
    if(!half || !lower) {free(half);free(lower);return -2;}
    RandomState rng;
    seed_random(&rng,(uint32_t)t->seed);
    double best=INFINITY;
    for(unsigned restart=0;restart<t->restarts;restart++) {
      initialize(x,n,c,k,&rng);
      refine(x,n,c,k,ids,half,lower,t->max_iter);
      for(size_t i=0;i<n;i++) {
        Piece d=subtract(x[i],c[ids[i]]);
        residual[2*i]=d.length*d.length;
        residual[2*i+1]=d.inc*d.inc;
      }
      double inertia=af_sum(residual,2*n);
      if(inertia<best) {
        best=inertia;
        memcpy(centers,c,k*sizeof(*c));
        memcpy(labels,ids,n*sizeof(*labels));
      }
    }
    free(half);free(lower);
  }
  size_t used=0;
  for(size_t h=0;h<k;h++) {
    int occupied=0;
    for(size_t i=0;i<n;i++) if(labels[i]==h) {labels[i]=(uint32_t)used;occupied=1;}
    if(occupied) {
      centers[used++]=(Piece){centers[h].length+mean.length,centers[h].inc+mean.inc};
    }
  }
  return (int)used;
}
