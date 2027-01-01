#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
typedef int jpeg_error_t;
#define JPEG_ERR_OK 0
typedef void *jpeg_dec_handle_t;
typedef enum { JPEG_PIXEL_FORMAT_RGB565_LE = 0 } jpeg_pixel_format_t;
typedef enum { JPEG_ROTATE_0D = 0 } jpeg_rotate_t;
typedef struct { jpeg_pixel_format_t output_type; struct { int width; int height; } scale; struct { int x; int y; } clipper; jpeg_rotate_t rotate; bool block_enable; } jpeg_dec_config_t;
typedef struct { uint8_t *inbuf; int inbuf_len; int inbuf_remain; uint8_t *outbuf; int out_size; } jpeg_dec_io_t;
typedef struct { uint16_t width; uint16_t height; uint8_t sample_method; } jpeg_dec_header_info_t;
jpeg_error_t jpeg_dec_open(jpeg_dec_config_t *cfg, jpeg_dec_handle_t *handle);
jpeg_error_t jpeg_dec_parse_header(jpeg_dec_handle_t h, jpeg_dec_io_t *io, jpeg_dec_header_info_t *info);
jpeg_error_t jpeg_dec_get_outbuf_len(jpeg_dec_handle_t h, int *len);
jpeg_error_t jpeg_dec_process(jpeg_dec_handle_t h, jpeg_dec_io_t *io);
jpeg_error_t jpeg_dec_close(jpeg_dec_handle_t h);
