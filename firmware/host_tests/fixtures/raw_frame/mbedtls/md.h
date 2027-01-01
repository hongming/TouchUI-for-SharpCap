#pragma once
#include <stddef.h>
typedef struct { int d[40]; } mbedtls_md_context_t;
typedef struct { int d; } mbedtls_md_info_t;
const mbedtls_md_info_t *mbedtls_md_info_from_type(int t);
int mbedtls_md_setup(mbedtls_md_context_t *c, const mbedtls_md_info_t *i, int h);
int mbedtls_md_hmac_starts(mbedtls_md_context_t *c, const unsigned char *k, size_t l);
int mbedtls_md_hmac_update(mbedtls_md_context_t *c, const unsigned char *i, size_t l);
int mbedtls_md_hmac_finish(mbedtls_md_context_t *c, unsigned char *o);
void mbedtls_md_free(mbedtls_md_context_t *c);
