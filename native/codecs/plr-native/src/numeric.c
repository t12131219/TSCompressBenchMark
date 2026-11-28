/* GPL-3.0-or-later; numeric port of upstream util.rs, Ryan Marcus 2019.
 * MPFR operations deliberately round each intermediate at 128 bits. */
#include "internal.h"
#include <mpfr.h>
int plr_near(double a,double b) {
    if(a==b) return 1;
    if(isinf(a)||isinf(b)) return 0;
    double d=fabs(a-b),x=fabs(a),y=fabs(b);
    return d<=DBL_EPSILON || d<=(y>x?y:x)*DBL_EPSILON;
}
double plr_slope(point p,point q) {
    if(!plr_near(p.x,q.x)) return (p.y-q.y)/(p.x-q.x);
    mpfr_t a,b,c,d;
    mpfr_inits2(128,a,b,c,d,(mpfr_ptr)0);
    mpfr_set_d(a,p.y,MPFR_RNDN); mpfr_set_d(b,q.y,MPFR_RNDN);
    mpfr_set_d(c,p.x,MPFR_RNDN); mpfr_set_d(d,q.x,MPFR_RNDN);
    mpfr_sub(a,a,b,MPFR_RNDN); mpfr_sub(c,c,d,MPFR_RNDN);
    mpfr_div(a,a,c,MPFR_RNDN); double v=mpfr_get_d(a,MPFR_RNDN);
    mpfr_clears(a,b,c,d,(mpfr_ptr)0); return v;
}
point plr_intersection(line l,line r) {
    double a=l.a,b=r.a,c=l.b,d=r.b;
    if(!plr_near(a,b)) { double den=a-b; point p={(d-c)/den,(a*d-b*c)/den}; return p; }
    mpfr_t ma,mb,mc,md,den,x,t,y;
    mpfr_inits2(128,ma,mb,mc,md,den,x,t,y,(mpfr_ptr)0);
    mpfr_set_d(ma,a,MPFR_RNDN); mpfr_set_d(mb,b,MPFR_RNDN);
    mpfr_set_d(mc,c,MPFR_RNDN); mpfr_set_d(md,d,MPFR_RNDN);
    mpfr_sub(den,ma,mb,MPFR_RNDN);
    mpfr_sub(x,md,mc,MPFR_RNDN); mpfr_div(x,x,den,MPFR_RNDN);
    mpfr_mul(y,ma,md,MPFR_RNDN); mpfr_mul(t,mb,mc,MPFR_RNDN);
    mpfr_sub(y,y,t,MPFR_RNDN); mpfr_div(y,y,den,MPFR_RNDN);
    point p={mpfr_get_d(x,MPFR_RNDN),mpfr_get_d(y,MPFR_RNDN)};
    mpfr_clears(ma,mb,mc,md,den,x,t,y,(mpfr_ptr)0); return p;
}
double plr_average(line l,line r) {
    if(!plr_near(l.a,r.a)) return (fmin(l.a,r.a)+fmax(l.a,r.a))/2.0;
    mpfr_t a,b; mpfr_inits2(128,a,b,(mpfr_ptr)0);
    mpfr_set_d(a,l.a,MPFR_RNDN); mpfr_set_d(b,r.a,MPFR_RNDN);
    mpfr_add(a,a,b,MPFR_RNDN); mpfr_div_ui(a,a,2,MPFR_RNDN);
    double v=mpfr_get_d(a,MPFR_RNDN); mpfr_clears(a,b,(mpfr_ptr)0); return v;
}
int plr_validate(const double *v,size_t n,double g,int algorithm,
                 plr_segment *s,size_t cap,size_t *count) {
    if(!count) return PLR_INVALID;
    *count=0;
    if(n>PLR_MAX_VALUES || !isfinite(g) || g<=0 || g>1e100 ||
       (algorithm!=PLR_GREEDY && algorithm!=PLR_OPTIMAL) || (n&&(!v||!s))) return PLR_INVALID;
    if(cap<n) return PLR_CAPACITY;
    for(size_t i=0;i<n;i++)
        if(!isfinite(v[i])||fabs(v[i])>1e100||!isfinite(v[i]+g)||
           !isfinite(v[i]-g)||v[i]+g==v[i]||v[i]-g==v[i]) return PLR_INVALID;
    return PLR_OK;
}

int plr_point_valid(double x,double y,double g){
 return isfinite(x)&&x<DBL_MAX&&isfinite(y)&&fabs(y)<=1e100&&
 isfinite(y+g)&&isfinite(y-g)&&y+g!=y&&y-g!=y;
}
