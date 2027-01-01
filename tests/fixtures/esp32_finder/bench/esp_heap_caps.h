#pragma once
#include <stddef.h>
#include <stdint.h>
typedef struct { size_t total_free_bytes; size_t total_allocated_bytes; size_t largest_free_block; size_t minimum_free_bytes; size_t allocated_blocks; size_t free_blocks; size_t total_blocks; } multi_heap_info_t;
#define MALLOC_CAP_SPIRAM 0x1
#define MALLOC_CAP_INTERNAL 0x2
#define MALLOC_CAP_8BIT 0x4
#define MALLOC_CAP_DMA 0x8
#define MALLOC_CAP_DEFAULT 0x10
void *heap_caps_calloc(size_t n, size_t s, uint32_t c);
void *heap_caps_malloc(size_t s, uint32_t c);
void *heap_caps_aligned_alloc(size_t a, size_t s, uint32_t c);
void *heap_caps_realloc(void *p, size_t s, uint32_t c);
void heap_caps_free(void *p);
size_t heap_caps_get_free_size(uint32_t c);
size_t heap_caps_get_largest_free_block(uint32_t c);
void heap_caps_get_info(multi_heap_info_t *info, uint32_t c);
#define heap_caps_aligned_calloc(a, n, s, c) calloc(n, s)
