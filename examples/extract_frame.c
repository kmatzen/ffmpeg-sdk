/* Print a zero-based video frame as a binary PPM on stdout. */
#include "ffir_video.h"
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv)
{
    if (argc != 3) {
        fprintf(stderr, "Usage: %s VIDEO FRAME_NUMBER > frame.ppm\n", argv[0]);
        return 2;
    }
    char *end;
    errno = 0;
    intmax_t index = strtoimax(argv[2], &end, 10);
    if (errno || end == argv[2] || *end || index < 0 || index > INT64_MAX) {
        fprintf(stderr, "Expected a nonnegative frame number\n");
        return 2;
    }

    ffir_reader *reader = NULL;
    ffir_frame *frame = NULL, *rgb = NULL;
    ffir_video_info info;
    int rc = ffir_reader_open(&reader, argv[1], &info);
    if (rc >= 0)
        rc = ffir_reader_seek_frame(reader, index);
    if (rc >= 0)
        rc = ffir_reader_read(reader, &frame, &info);
    ffir_reader_close(reader);

    /* The frame owns its pixels after close. Use automatic matrix and range. */
    if (rc > 0)
        rc = ffir_frame_convert(frame, "rgb24", 2, 0, &rgb);
    ffir_frame_release(frame);
    if (!rgb) {
        char error[256] = "End of video";
        if (rc < 0)
            ffir_video_error(rc, error, sizeof(error));
        fprintf(stderr, "%s\n", error);
        return 1;
    }

    int stride;
    const uint8_t *pixels = ffir_frame_plane(rgb, 0, &stride);
    size_t bytes = (size_t)info.width * 3;
    int ok = pixels && printf("P6\n%d %d\n255\n", info.width, info.height) > 0;
    for (int y = 0; ok && y < info.height; ++y)
        ok = fwrite(pixels + (ptrdiff_t)y * stride, 1, bytes, stdout) == bytes;
    ffir_frame_release(rgb);
    return ok && fflush(stdout) == 0 ? 0 : 1;
}
