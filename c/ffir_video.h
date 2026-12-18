#ifndef FFIR_VIDEO_H
#define FFIR_VIDEO_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

/* Independent, single-threaded sessions. Negative results are AVERROR values.
 * No public struct contains libav types. ABI version 1. */
typedef struct ffir_reader ffir_reader;
typedef struct ffir_writer ffir_writer;
typedef struct ffir_frame ffir_frame;
typedef struct ffir_device ffir_device;

/* Compiled device types, not a probe of installed hardware. NULL ends the list. */
const char *ffir_device_type(int index);
int ffir_device_open(ffir_device **out, const char *name, const char *selector);
void ffir_device_close(ffir_device *);
/* Returns "cpu" or the libav device type name. Transfers return owned frames. */
const char *ffir_frame_device(const ffir_frame *);
/* Borrowed CUDA device address, never a host pointer. Retain the frame until
 * all reads finish. Pitch and visible row length are in bytes. */
typedef struct {
    uintptr_t address;
    int pitch, row_bytes, rows;
} ffir_cuda_plane;
int ffir_frame_cuda_plane(const ffir_frame *, int plane, ffir_cuda_plane *out);
/* Upload accepts CPU frames in supported native layouts on Vulkan and VideoToolbox.
 * Download returns a readable CPU frame. Frames outlive their device handles. */
int ffir_frame_upload(const ffir_frame *, ffir_device *, ffir_frame **out);
int ffir_frame_download(const ffir_frame *, ffir_frame **out);
typedef struct {
    int width, height, fps_num, fps_den, tb_num, tb_den;
    int matrix, range, primaries, transfer; /* libav color enums */
    int64_t pts, duration;                  /* INT64_MIN means missing PTS */
} ffir_video_info;

/* Additive inspection API. Names refer to static libav strings. Chroma
 * factors are luma samples per chroma sample (0 for RGB or monochrome). */
typedef struct {
    const char *format, *matrix, *range, *primaries, *transfer, *chroma_location;
    int bit_depth, chroma_width_factor, chroma_height_factor, rgb;
    int matrix_code, range_code, primaries_code, transfer_code, chroma_location_code;
} ffir_signal;
int ffir_reader_signal(const ffir_reader *, ffir_signal *);
int ffir_frame_signal(const ffir_frame *, ffir_signal *);
/* Advance like read(), but do not retain pixels. Returns 1, 0 (EOF), or a negative error. */
int ffir_reader_next_pts(ffir_reader *, int64_t *pts);

void ffir_video_error(int code, char *message, size_t size);
int ffir_reader_open(ffir_reader **out, const char *path, ffir_video_info *info);
/* NULL device selects CPU. A requested device never falls back to CPU frames. */
int ffir_reader_open_device(ffir_reader **out, const char *path, ffir_video_info *info,
                            const ffir_device *device);
/* 1 = frame, 0 = EOF. The caller owns the returned reference. */
int ffir_reader_read(ffir_reader *, ffir_frame **out, ffir_video_info *info);
/* Exact presentation order. A backward seek reopens the source. */
int ffir_reader_seek_frame(ffir_reader *, int64_t index);
/* Fast path for a known unique presentation timestamp from the same stream.
 * On failure the original cursor is unchanged. */
int ffir_reader_seek_indexed(ffir_reader *, int64_t index, int64_t pts);
const char *ffir_reader_codec(const ffir_reader *);
const char *ffir_reader_format(const ffir_reader *);
void ffir_reader_close(ffir_reader *);
ffir_frame *ffir_frame_retain(const ffir_frame *);
void ffir_frame_release(ffir_frame *);
typedef struct {
    /* Red, green, blue and white xy coordinates. Missing fields have no defaults. */
    double xy[8], peak, minimum;
    unsigned max_cll, max_fall;
    int has_primaries, has_luminance, has_light;
} ffir_hdr_info;
int ffir_frame_hdr(const ffir_frame *, ffir_hdr_info *);
/* Presence on the decoded frame only. No payload parsing or tone mapping. */
enum {
    FFIR_HDR10_PLUS = 1,
    FFIR_DOVI_RPU = 2,
    FFIR_DOVI_METADATA = 4,
    FFIR_HDR_VIVID = 8
};
/* Returns a bitmask of the above flags, or a negative AVERROR. */
int ffir_frame_dynamic_hdr(const ffir_frame *);
const char *ffir_frame_format(const ffir_frame *);
/* CPU only. Borrowed plane valid while its frame reference is alive. */
const uint8_t *ffir_frame_plane(const ffir_frame *, int plane, int *stride);
/* RGB24/BGR24/RGB48LE/BGR48LE. matrix and range override source tags,
 * or use 2 (unspecified matrix) and 0 (unspecified range) for auto. */
int ffir_frame_convert(const ffir_frame *, const char *format, int matrix, int range,
                       ffir_frame **out);

/* Constant-rate video. 'info' describes encoded color and frame rate.
 * input_format is packed RGB/BGR. HEVC parameters are optional. */
int ffir_writer_open(ffir_writer **out, const char *path, const ffir_video_info *info,
                     const char *encoder, const char *input_format, const char *pixel_format,
                     const char *hevc_params);
int ffir_writer_write(ffir_writer *, const uint8_t *data, size_t bytes, int stride);
/* Finalizes the stream and destroys the handle, even on failure. */
int ffir_writer_close(ffir_writer *);
#ifdef __cplusplus
}
#endif
#endif
