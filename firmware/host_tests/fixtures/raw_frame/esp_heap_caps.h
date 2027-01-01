#pragma once
#include <stddef.h>
void *heap_caps_calloc(size_t n, size_t s, unsigned c);
void *heap_caps_malloc(size_t s, unsigned c);
#define MALLOC_CAP_SPIRAM 0
#define MALLOC_CAP_8BIT 0
