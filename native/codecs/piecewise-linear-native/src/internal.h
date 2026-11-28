#ifndef PL_INTERNAL_H
#define PL_INTERNAL_H
#include "plts.h"
int pl_check(const double*,size_t,const pl_config*);
int pl_check_ex(const double*,const double*,size_t,const pl_config*,size_t);
int pl_store(const pl_model*,size_t,size_t,pl_blob*);
#endif
