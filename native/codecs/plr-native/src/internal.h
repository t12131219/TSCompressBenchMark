/* GPL-3.0-or-later */
#ifndef PLR_INTERNAL_H
#define PLR_INTERNAL_H
#include "plr.h"
#include <float.h>
#include <math.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct { double x,y; } point;
typedef struct { double a,b; } line;
int plr_near(double, double);
double plr_slope(point,point);
point plr_intersection(line,line);
double plr_average(line,line);
int plr_point_valid(double,double,double);
int plr_validate(const double*,size_t,double,int,plr_segment*,size_t,size_t*);
#ifdef __cplusplus
}
#endif
static inline line line_to(point p,point q) {
    double a=plr_slope(p,q);
    line r={a,-a*p.x+p.y}; return r;
}
static inline int above(point p,line l) { return p.y>l.a*p.x+l.b; }
static inline int below(point p,line l) { return p.y<l.a*p.x+l.b; }
static inline point bound(point p,double g) { p.y+=g; return p; }
#endif
