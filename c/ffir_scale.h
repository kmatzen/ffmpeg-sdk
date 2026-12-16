#ifndef FFIR_SCALE_H
#define FFIR_SCALE_H

#include <errno.h>
#include <libavutil/frame.h>
#include <libswscale/swscale.h>

/* The session and pipeline backends must make the same decision on every
 * frame. A cached swscale context alone cannot detect new color tags. */
static inline int ffir_configure_scale(struct SwsContext *s, int matrix, int range, int height,
                                       int writing) {
    if (matrix == AVCOL_SPC_UNSPECIFIED || matrix == AVCOL_SPC_RGB)
        matrix = height >= 720 ? SWS_CS_ITU709 : SWS_CS_ITU601;
    // sws_getCoefficients silently substitutes its default for unsupported
    // encodings. Make that choice explicit and keep the raw tag available.
    if (matrix != AVCOL_SPC_BT709 && matrix != AVCOL_SPC_FCC && matrix != AVCOL_SPC_BT470BG &&
        matrix != AVCOL_SPC_SMPTE170M && matrix != AVCOL_SPC_SMPTE240M &&
        matrix != AVCOL_SPC_BT2020_NCL)
        matrix = SWS_CS_DEFAULT;
    const int *coeff = sws_getCoefficients(matrix);
    if (!coeff)
        return AVERROR(EINVAL);
    int full = range == AVCOL_RANGE_JPEG;
    return sws_setColorspaceDetails(s, coeff, writing ? 1 : full, coeff, writing ? full : 1, 0,
                                    1 << 16, 1 << 16);
}

static inline int ffir_scale_packed(struct SwsContext **cache, const AVFrame *src, AVFrame *dst,
                                    int matrix, int range) {
    *cache = sws_getCachedContext(*cache, src->width, src->height, src->format, dst->width,
                                  dst->height, dst->format, SWS_BILINEAR, NULL, NULL, NULL);
    if (!*cache)
        return AVERROR(EINVAL);
    if (matrix == AVCOL_SPC_UNSPECIFIED)
        matrix = src->colorspace;
    if (range == AVCOL_RANGE_UNSPECIFIED)
        range = src->color_range;
    int rc = ffir_configure_scale(*cache, matrix, range, src->height, 0);
    if (rc < 0)
        return rc;
    rc = sws_scale(*cache, (const uint8_t *const *)src->data, src->linesize, 0, src->height,
                   dst->data, dst->linesize);
    if (rc < 0)
        return rc;
    return rc == dst->height ? 0 : AVERROR_INVALIDDATA;
}
#endif
