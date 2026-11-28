#include "cameo.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <limits.h>
static int integer(const char *s,int *out){
  char *end=NULL;errno=0;long v=strtol(s,&end,10);
  if(errno||end==s||*end||v<INT_MIN||v>INT_MAX)return -1;
  *out=(int)v;return 0;
}
static int number(const char *s,double *out){
  char *end=NULL;errno=0;double v=strtod(s,&end);
  if(errno||end==s||*end)return -1;
  *out=v;return 0;
}
/* One frame: input/output raw f64 are host endian; CAM1 is always LE. */
int main(int argc, char **argv) {
  if (argc < 4 || argc>10 || (!strcmp(argv[1],"decode") && argc!=4)) {
    fprintf(stderr,
            "usage: %s encode|decode input output [variant 0..3] [threads] [lags] [hops] [kappa] [threshold]\n",
            argv[0]);
    return 2;
  }
  FILE *f = fopen(argv[2], "rb");
  if (!f) {
    perror(argv[2]);
    return 1;
  }
  if (fseek(f, 0, SEEK_END)) {
    fclose(f);
    return 1;
  }
  long sz = ftell(f);
  rewind(f);
  if (sz <= 0 || sz > 600000) {
    fclose(f);
    return 1;
  }
  unsigned char *in = (unsigned char *)malloc((size_t)sz);
  unsigned char *out = (unsigned char *)malloc(600000);
  if (!in || !out) {
    free(in);
    free(out);
    fclose(f);
    return 1;
  }
  if (fread(in, 1, (size_t)sz, f) != (size_t)sz) {
    free(in);
    free(out);
    fclose(f);
    return 1;
  }
  fclose(f);
  size_t len = 0;
  int rc;
  if (!strcmp(argv[1], "encode")) {
    cameo_options o = {0,16,8,4,4,.01};
    int invalid=(argc>4 && integer(argv[4],&o.variant)) ||
        (argc>5 && integer(argv[5],&o.threads)) ||
        (argc>6 && integer(argv[6],&o.lags)) ||
        (argc>7 && integer(argv[7],&o.hops)) ||
        (argc>8 && integer(argv[8],&o.kappa)) ||
        (argc>9 && number(argv[9],&o.threshold));
    rc = invalid || sz % 8 ? -1
                : cameo_encode((double *)in, (size_t)sz / 8, &o, out, 600000,
                               &len);
  } else if (!strcmp(argv[1], "decode")) {
    rc = cameo_decode(in, (size_t)sz, (double *)out, 75000, &len);
    len *= 8;
  } else
    rc = -1;
  if (rc) {
    fprintf(stderr, "codec error %d\n", rc);
    free(in);
    free(out);
    return 1;
  }
  f = fopen(argv[3], "wb");
  if (!f) {
    perror(argv[3]);
    free(in);
    free(out);
    return 1;
  }
  int ok = fwrite(out, 1, len, f) == len;
  int closed = fclose(f);
  free(in);
  free(out);
  return ok && !closed ? 0 : 1;
}
