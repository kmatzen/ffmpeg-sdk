#define _POSIX_C_SOURCE 200809L
#include "ffir_video.h"
#include "ffir_scale.h"
#include <errno.h>
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/hwcontext.h>
#include <libavutil/imgutils.h>
#include <libavutil/mastering_display_metadata.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>
#include <string.h>

struct ffir_frame {
    AVFrame *av;
};
struct ffir_device {
    AVBufferRef *context;
    AVBufferRef *pool;
};

const char *ffir_device_type(int index) {
    enum AVHWDeviceType type = AV_HWDEVICE_TYPE_NONE;
    if (index < 0)
        return NULL;
    do {
        type = av_hwdevice_iterate_types(type);
        if (type == AV_HWDEVICE_TYPE_NONE)
            return NULL;
    } while (index--);
    return av_hwdevice_get_type_name(type);
}

int ffir_device_open(ffir_device **out, const char *name, const char *selector) {
    if (!out || !name)
        return AVERROR(EINVAL);
    *out = NULL;
    enum AVHWDeviceType type = av_hwdevice_find_type_by_name(name);
    if (type == AV_HWDEVICE_TYPE_NONE)
        return AVERROR(ENOSYS);
    ffir_device *device = av_mallocz(sizeof(*device));
    if (!device)
        return AVERROR(ENOMEM);
    int rc = av_hwdevice_ctx_create(&device->context, type, selector, NULL, 0);
    if (rc < 0) {
        av_free(device);
        return rc;
    }
    *out = device;
    return 0;
}

void ffir_device_close(ffir_device *device) {
    if (device) {
        av_buffer_unref(&device->pool);
        av_buffer_unref(&device->context);
        av_free(device);
    }
}

static AVHWFramesContext *frames_context(const AVFrame *v) {
    return v->hw_frames_ctx ? (AVHWFramesContext *)v->hw_frames_ctx->data : NULL;
}

const char *ffir_frame_device(const ffir_frame *f) {
    if (!f)
        return NULL;
    const AVHWFramesContext *ctx = frames_context(f->av);
    return ctx ? av_hwdevice_get_type_name(ctx->device_ctx->type) : "cpu";
}

int ffir_frame_cuda_plane(const ffir_frame *f, int plane, ffir_cuda_plane *out) {
    if (!out)
        return AVERROR(EINVAL);
    *out = (ffir_cuda_plane){0};
    if (!f || plane < 0 || plane >= 4)
        return AVERROR(EINVAL);
    const AVFrame *v = f->av;
    const AVHWFramesContext *ctx = frames_context(v);
    if (!ctx || ctx->device_ctx->type != AV_HWDEVICE_TYPE_CUDA || v->format != AV_PIX_FMT_CUDA)
        return AVERROR(ENOSYS);
    int row = av_image_get_linesize(ctx->sw_format, v->width, plane);
    if (!v->data[plane] || row <= 0 || v->linesize[plane] < row)
        return AVERROR(EINVAL);
    ptrdiff_t pitches[4] = {0};
    size_t sizes[4];
    pitches[plane] = v->linesize[plane];
    int rc = av_image_fill_plane_sizes(sizes, ctx->sw_format, v->height, pitches);
    if (rc < 0)
        return rc;
    size_t rows = sizes[plane] / pitches[plane];
    if (!rows || rows > (size_t)v->height)
        return AVERROR(EINVAL);
    *out = (ffir_cuda_plane){(uintptr_t)v->data[plane], v->linesize[plane], row, (int)rows};
    return 0;
}

/* A pool belongs to the upload device. Each frame keeps its own reference
 * across pool changes and device destruction. */
static int prepare_pool(ffir_device *device, const AVFrame *src) {
    if (device->pool) {
        AVHWFramesContext *pool = (AVHWFramesContext *)device->pool->data;
        if (pool->width == src->width && pool->height == src->height &&
            pool->sw_format == src->format)
            return 0;
    }
    enum AVHWDeviceType type = ((AVHWDeviceContext *)device->context->data)->type;
    if (type != AV_HWDEVICE_TYPE_VULKAN && type != AV_HWDEVICE_TYPE_VIDEOTOOLBOX)
        return AVERROR(ENOSYS);
    AVHWFramesConstraints *limits = av_hwdevice_get_hwframe_constraints(device->context, NULL);
    if (!limits)
        return AVERROR(ENOSYS);
    enum AVPixelFormat hw = limits->valid_hw_formats ? limits->valid_hw_formats[0] : AV_PIX_FMT_NONE;
    int supported = 0;
    for (const enum AVPixelFormat *p = limits->valid_sw_formats; p && *p != AV_PIX_FMT_NONE; p++)
        if (*p == src->format)
            supported = 1;
    av_hwframe_constraints_free(&limits);
    if (!supported || hw == AV_PIX_FMT_NONE)
        return AVERROR(ENOSYS);
    AVBufferRef *ref = av_hwframe_ctx_alloc(device->context);
    if (!ref)
        return AVERROR(ENOMEM);
    AVHWFramesContext *pool = (AVHWFramesContext *)ref->data;
    pool->format = hw;
    pool->sw_format = src->format;
    pool->width = src->width;
    pool->height = src->height;
    int rc = av_hwframe_ctx_init(ref);
    if (rc < 0) {
        av_buffer_unref(&ref);
        return rc;
    }
    av_buffer_unref(&device->pool);
    device->pool = ref;
    return 0;
}

static int transfer(const ffir_frame *src, ffir_device *device, ffir_frame **out) {
    if (!out || !src)
        return AVERROR(EINVAL);
    *out = NULL;
    if (device && src->av->hw_frames_ctx)
        return AVERROR(EINVAL);
    if (!device && !src->av->hw_frames_ctx) {
        *out = ffir_frame_retain(src);
        return *out ? 0 : AVERROR(ENOMEM);
    }
    AVFrame *v = av_frame_alloc();
    if (!v)
        return AVERROR(ENOMEM);
    int rc = 0;
    if (device) {
        rc = prepare_pool(device, src->av);
        if (rc >= 0)
            rc = av_hwframe_get_buffer(device->pool, v, 0);
    }
    if (rc >= 0)
        rc = av_hwframe_transfer_data(v, src->av, 0);
    if (rc >= 0)
        rc = av_frame_copy_props(v, src->av);
    if (rc >= 0) {
        *out = ffir_frame_retain(&(ffir_frame){v});
        if (!*out)
            rc = AVERROR(ENOMEM);
    }
    av_frame_free(&v);
    return rc;
}

int ffir_frame_upload(const ffir_frame *src, ffir_device *device, ffir_frame **out) {
    return device ? transfer(src, device, out) : AVERROR(EINVAL);
}

int ffir_frame_download(const ffir_frame *src, ffir_frame **out) {
    return transfer(src, NULL, out);
}

struct ffir_reader {
    AVFormatContext *fmt;
    AVCodecContext *dec;
    AVPacket *packet;
    AVFrame *decoded;
    int stream, draining, pending;
    int64_t next;
    char *path;
    ffir_video_info info;
};

void ffir_video_error(int code, char *message, size_t size) { av_strerror(code, message, size); }

const char *ffir_reader_codec(const ffir_reader *r) {
    return r ? avcodec_get_name(r->dec->codec_id) : NULL;
}

const char *ffir_reader_format(const ffir_reader *r) {
    return r ? av_get_pix_fmt_name(r->dec->pix_fmt) : NULL;
}

static const char *known(const char *name) { return name ? name : "unknown"; }

static void describe_signal(ffir_signal *out, int fmt, int matrix, int range, int primaries,
                            int transfer, int location) {
    const AVPixFmtDescriptor *desc = av_pix_fmt_desc_get(fmt);
    *out = (ffir_signal){
        .format = known(av_get_pix_fmt_name(fmt)),
        .matrix = known(av_color_space_name(matrix)),
        .range = known(av_color_range_name(range)),
        .primaries = known(av_color_primaries_name(primaries)),
        .transfer = known(av_color_transfer_name(transfer)),
        .chroma_location = known(av_chroma_location_name(location)),
        .matrix_code = matrix,
        .range_code = range,
        .primaries_code = primaries,
        .transfer_code = transfer,
        .chroma_location_code = location,
    };
    if (!desc || !desc->nb_components)
        return;
    out->bit_depth = desc->comp[0].depth;
    out->rgb = !!(desc->flags & AV_PIX_FMT_FLAG_RGB);
    if (desc->nb_components >= 3 && !out->rgb) {
        out->chroma_width_factor = 1 << desc->log2_chroma_w;
        out->chroma_height_factor = 1 << desc->log2_chroma_h;
    }
}

int ffir_reader_signal(const ffir_reader *r, ffir_signal *out) {
    if (!r || !out)
        return AVERROR(EINVAL);
    const AVCodecParameters *p = r->fmt->streams[r->stream]->codecpar;
    describe_signal(out, p->format, p->color_space, p->color_range, p->color_primaries,
                    p->color_trc, p->chroma_location);
    return 0;
}

int ffir_frame_signal(const ffir_frame *f, ffir_signal *out) {
    if (!f || !out)
        return AVERROR(EINVAL);
    const AVFrame *v = f->av;
    const AVHWFramesContext *pool = frames_context(v);
    describe_signal(out, pool ? pool->sw_format : v->format, v->colorspace, v->color_range,
                    v->color_primaries, v->color_trc, v->chroma_location);
    return 0;
}

void ffir_reader_close(ffir_reader *r) {
    if (!r)
        return;
    av_frame_free(&r->decoded);
    av_packet_free(&r->packet);
    avcodec_free_context(&r->dec);
    avformat_close_input(&r->fmt);
    av_free(r->path);
    av_free(r);
}

static enum AVPixelFormat select_hardware(AVCodecContext *ctx, const enum AVPixelFormat *formats) {
    const AVCodecHWConfig *config = ctx->opaque;
    for (; *formats != AV_PIX_FMT_NONE; formats++)
        if (*formats == config->pix_fmt)
            return *formats;
    return AV_PIX_FMT_NONE;
}

static int configure_device(AVCodecContext *dec, const AVCodec *codec, AVBufferRef *device) {
    enum AVHWDeviceType type = ((AVHWDeviceContext *)device->data)->type;
    for (int i = 0;; i++) {
        const AVCodecHWConfig *config = avcodec_get_hw_config(codec, i);
        if (!config)
            return AVERROR(ENOSYS);
        if (config->device_type != type ||
            !(config->methods & AV_CODEC_HW_CONFIG_METHOD_HW_DEVICE_CTX))
            continue;
        dec->hw_device_ctx = av_buffer_ref(device);
        if (!dec->hw_device_ctx)
            return AVERROR(ENOMEM);
        // The immutable codec configuration stays valid when seek swaps the reader.
        dec->opaque = (void *)config;
        dec->get_format = select_hardware;
        return 0;
    }
}

static int reader_open(ffir_reader **out, const char *path, ffir_video_info *info,
                       AVBufferRef *device) {
    if (!out || !path || !info)
        return AVERROR(EINVAL);
    *out = NULL;
    ffir_reader *r = av_mallocz(sizeof(*r));
    if (!r)
        return AVERROR(ENOMEM);
    int rc = avformat_open_input(&r->fmt, path, NULL, NULL);
    if (rc < 0)
        goto fail;
    if ((rc = avformat_find_stream_info(r->fmt, NULL)) < 0)
        goto fail;
    const AVCodec *codec = NULL;
    rc = av_find_best_stream(r->fmt, AVMEDIA_TYPE_VIDEO, -1, -1, &codec, 0);
    if (rc < 0)
        goto fail;
    r->stream = rc;
    AVStream *s = r->fmt->streams[r->stream];
    r->dec = avcodec_alloc_context3(codec);
    r->packet = av_packet_alloc();
    r->decoded = av_frame_alloc();
    r->path = av_strdup(path);
    if (!r->dec || !r->packet || !r->decoded || !r->path) {
        rc = AVERROR(ENOMEM);
        goto fail;
    }
    if ((rc = avcodec_parameters_to_context(r->dec, s->codecpar)) < 0)
        goto fail;
    if (device && (rc = configure_device(r->dec, codec, device)) < 0)
        goto fail;
    r->dec->pkt_timebase = s->time_base;
    if ((rc = avcodec_open2(r->dec, codec, NULL)) < 0)
        goto fail;
    AVRational fps = av_guess_frame_rate(r->fmt, s, NULL);
    *info = r->info = (ffir_video_info){r->dec->width,
                                        r->dec->height,
                                        fps.num,
                                        fps.den,
                                        s->time_base.num,
                                        s->time_base.den,
                                        r->dec->colorspace,
                                        r->dec->color_range,
                                        r->dec->color_primaries,
                                        r->dec->color_trc,
                                        AV_NOPTS_VALUE,
                                        0};
    *out = r;
    return 0;
fail:
    ffir_reader_close(r);
    return rc;
}

int ffir_reader_open(ffir_reader **out, const char *path, ffir_video_info *info) {
    return reader_open(out, path, info, NULL);
}

int ffir_reader_open_device(ffir_reader **out, const char *path, ffir_video_info *info,
                            const ffir_device *device) {
    return reader_open(out, path, info, device ? device->context : NULL);
}

static int decode(ffir_reader *r) {
    if (r->pending) {
        r->pending = 0;
        r->next++;
        return 1;
    }
    for (;;) {
        int rc = avcodec_receive_frame(r->dec, r->decoded);
        if (!rc) {
            if (r->dec->get_format == select_hardware) {
                const AVCodecHWConfig *config = r->dec->opaque;
                const AVHWFramesContext *pool = frames_context(r->decoded);
                if (!pool || pool->device_ctx->type != config->device_type)
                    return AVERROR(ENOSYS);
            }
            r->next++;
            return 1;
        }
        if (rc == AVERROR_EOF)
            return 0;
        if (rc != AVERROR(EAGAIN) || r->draining)
            return rc;
        for (;;) {
            rc = av_read_frame(r->fmt, r->packet);
            if (rc == AVERROR_EOF) {
                r->draining = 1;
                rc = avcodec_send_packet(r->dec, NULL);
                break;
            }
            if (rc < 0)
                return rc;
            int selected = r->packet->stream_index == r->stream;
            if (selected)
                rc = avcodec_send_packet(r->dec, r->packet);
            av_packet_unref(r->packet);
            if (selected)
                break;
        }
        if (rc < 0)
            return rc;
    }
}

int ffir_reader_next_pts(ffir_reader *r, int64_t *pts) {
    if (!r || !pts)
        return AVERROR(EINVAL);
    int rc = decode(r);
    if (rc == 1)
        *pts = r->decoded->best_effort_timestamp;
    return rc;
}

ffir_frame *ffir_frame_retain(const ffir_frame *src) {
    if (!src)
        return NULL;
    ffir_frame *f = av_malloc(sizeof(*f));
    if (!f)
        return NULL;
    f->av = av_frame_clone(src->av);
    if (!f->av) {
        av_free(f);
        return NULL;
    }
    return f;
}

void ffir_frame_release(ffir_frame *f) {
    if (f) {
        av_frame_free(&f->av);
        av_free(f);
    }
}

int ffir_reader_read(ffir_reader *r, ffir_frame **out, ffir_video_info *info) {
    if (!r || !out || !info)
        return AVERROR(EINVAL);
    *out = NULL;
    int rc = decode(r);
    if (rc <= 0)
        return rc;
    AVFrame *v = r->decoded;
    *info = r->info;
    info->width = v->width;
    info->height = v->height;
    info->pts = v->best_effort_timestamp;
    info->duration = v->duration;
    info->matrix = v->colorspace;
    info->range = v->color_range;
    info->primaries = v->color_primaries;
    info->transfer = v->color_trc;
    *out = ffir_frame_retain(&(ffir_frame){v});
    return *out ? 1 : AVERROR(ENOMEM);
}

int ffir_reader_seek_indexed(ffir_reader *r, int64_t index, int64_t pts) {
    if (!r || index < 0 || index == INT64_MAX || pts == AV_NOPTS_VALUE)
        return AVERROR(EINVAL);
    // A separate cursor makes an inaccurate or failed landing reversible.
    ffir_reader *probe = NULL;
    ffir_video_info info;
    int rc = reader_open(&probe, r->path, &info, r->dec->hw_device_ctx);
    if (rc < 0)
        return rc;
    rc = av_seek_frame(probe->fmt, probe->stream, pts, AVSEEK_FLAG_BACKWARD);
    if (rc < 0)
        goto done;
    avcodec_flush_buffers(probe->dec);
    while ((rc = decode(probe)) > 0) {
        int64_t actual = probe->decoded->best_effort_timestamp;
        if (actual == AV_NOPTS_VALUE || actual > pts) {
            rc = AVERROR_INVALIDDATA;
            break;
        }
        if (actual != pts)
            continue;
        probe->pending = 1;
        probe->next = index;
        ffir_reader old = *r;
        *r = *probe;
        *probe = old;
        ffir_reader_close(probe);
        return 0;
    }
done:
    ffir_reader_close(probe);
    return rc < 0 ? rc : AVERROR_EOF;
}

int ffir_reader_seek_frame(ffir_reader *r, int64_t index) {
    if (!r || index < 0)
        return AVERROR(EINVAL);
    if (index < r->next) {
        ffir_reader *fresh = NULL;
        ffir_video_info info;
        int rc = reader_open(&fresh, r->path, &info, r->dec->hw_device_ctx);
        if (rc < 0)
            return rc;
        ffir_reader old = *r;
        *r = *fresh;
        *fresh = old;
        ffir_reader_close(fresh);
    }
    while (r->next < index) {
        int rc = decode(r);
        if (rc <= 0)
            return rc < 0 ? rc : AVERROR_EOF;
    }
    return 0;
}

int ffir_frame_hdr(const ffir_frame *f, ffir_hdr_info *out) {
    if (!f || !out)
        return AVERROR(EINVAL);
    memset(out, 0, sizeof(*out));
    const AVFrameSideData *sd =
        av_frame_get_side_data(f->av, AV_FRAME_DATA_MASTERING_DISPLAY_METADATA);
    if (sd && sd->size >= sizeof(AVMasteringDisplayMetadata)) {
        const AVMasteringDisplayMetadata *m = (const AVMasteringDisplayMetadata *)sd->data;
        if ((out->has_primaries = m->has_primaries)) {
            for (int i = 0; i < 6; i++)
                out->xy[i] = av_q2d(m->display_primaries[i / 2][i % 2]);
            for (int i = 0; i < 2; i++)
                out->xy[6 + i] = av_q2d(m->white_point[i]);
        }
        if ((out->has_luminance = m->has_luminance)) {
            out->peak = av_q2d(m->max_luminance);
            out->minimum = av_q2d(m->min_luminance);
        }
    }
    sd = av_frame_get_side_data(f->av, AV_FRAME_DATA_CONTENT_LIGHT_LEVEL);
    if (sd && sd->size >= sizeof(AVContentLightMetadata)) {
        const AVContentLightMetadata *light = (const AVContentLightMetadata *)sd->data;
        out->has_light = 1;
        out->max_cll = light->MaxCLL;
        out->max_fall = light->MaxFALL;
    }
    return out->has_primaries || out->has_luminance || out->has_light;
}

int ffir_frame_dynamic_hdr(const ffir_frame *f) {
    if (!f)
        return AVERROR(EINVAL);
    int flags = 0;
    if (av_frame_get_side_data(f->av, AV_FRAME_DATA_DYNAMIC_HDR_PLUS))
        flags |= FFIR_HDR10_PLUS;
#if LIBAVUTIL_VERSION_MAJOR >= 57
    if (av_frame_get_side_data(f->av, AV_FRAME_DATA_DOVI_RPU_BUFFER))
        flags |= FFIR_DOVI_RPU;
    if (av_frame_get_side_data(f->av, AV_FRAME_DATA_DOVI_METADATA))
        flags |= FFIR_DOVI_METADATA;
#endif
#if LIBAVUTIL_VERSION_INT >= AV_VERSION_INT(57, 28, 100)
    if (av_frame_get_side_data(f->av, AV_FRAME_DATA_DYNAMIC_HDR_VIVID))
        flags |= FFIR_HDR_VIVID;
#endif
    return flags;
}

const char *ffir_frame_format(const ffir_frame *f) {
    return f ? av_get_pix_fmt_name(f->av->format) : NULL;
}

const uint8_t *ffir_frame_plane(const ffir_frame *f, int plane, int *stride) {
    if (!f || f->av->hw_frames_ctx || !stride || plane < 0 || plane >= 4)
        return NULL;
    *stride = f->av->linesize[plane];
    return f->av->data[plane];
}

static int packed_bytes(enum AVPixelFormat fmt) {
    switch (fmt) {
    case AV_PIX_FMT_RGB24:
    case AV_PIX_FMT_BGR24:
        return 3;
    case AV_PIX_FMT_RGB48LE:
    case AV_PIX_FMT_BGR48LE:
        return 6;
    default:
        return 0;
    }
}

int ffir_frame_convert(const ffir_frame *src, const char *format, int matrix, int range,
                       ffir_frame **out) {
    if (!src || !format || !out)
        return AVERROR(EINVAL);
    *out = NULL;
    AVFrame *v = src->av;
    if (v->hw_frames_ctx)
        return AVERROR(ENOSYS);
    enum AVPixelFormat fmt = av_get_pix_fmt(format);
    if (!packed_bytes(fmt))
        return AVERROR(EINVAL);
    if (v->format == fmt) {
        *out = ffir_frame_retain(src);
        return *out ? 0 : AVERROR(ENOMEM);
    }
    AVFrame *dst = av_frame_alloc();
    if (!dst)
        return AVERROR(ENOMEM);
    dst->width = v->width;
    dst->height = v->height;
    dst->format = fmt;
    dst->colorspace = AVCOL_SPC_RGB;
    dst->color_range = AVCOL_RANGE_JPEG;
    dst->color_primaries = v->color_primaries;
    dst->color_trc = v->color_trc;
    int rc = av_frame_get_buffer(dst, 32);
    if (rc < 0)
        goto done;
    struct SwsContext *s = NULL;
    rc = ffir_scale_packed(&s, v, dst, matrix, range);
    sws_freeContext(s);
    if (rc >= 0) {
        *out = ffir_frame_retain(&(ffir_frame){dst});
        rc = *out ? 0 : AVERROR(ENOMEM);
    }
done:
    av_frame_free(&dst);
    return rc;
}

struct ffir_writer {
    AVFormatContext *fmt;
    AVCodecContext *enc;
    AVFrame *frame;
    AVPacket *pkt;
    struct SwsContext *scale;
    int row_bytes, started;
    int64_t next;
};

static int encode(ffir_writer *w, AVFrame *frame) {
    int rc = avcodec_send_frame(w->enc, frame);
    if (rc < 0)
        return rc;
    for (;;) {
        rc = avcodec_receive_packet(w->enc, w->pkt);
        if (rc == AVERROR_EOF || (frame && rc == AVERROR(EAGAIN)))
            return 0;
        if (rc < 0)
            return rc;
        av_packet_rescale_ts(w->pkt, w->enc->time_base, w->fmt->streams[0]->time_base);
        w->pkt->stream_index = 0;
        rc = av_interleaved_write_frame(w->fmt, w->pkt);
        av_packet_unref(w->pkt);
        if (rc < 0)
            return rc;
    }
}

int ffir_writer_close(ffir_writer *w) {
    if (!w)
        return 0;
    int rc = 0;
    if (w->started) {
        rc = encode(w, NULL);
        int trailer = av_write_trailer(w->fmt);
        if (rc >= 0)
            rc = trailer;
    }
    if (w->fmt && w->fmt->pb) {
        int io = avio_closep(&w->fmt->pb);
        if (rc >= 0)
            rc = io;
    }
    sws_freeContext(w->scale);
    av_frame_free(&w->frame);
    av_packet_free(&w->pkt);
    avcodec_free_context(&w->enc);
    avformat_free_context(w->fmt);
    av_free(w);
    return rc;
}

int ffir_writer_open(ffir_writer **out, const char *path, const ffir_video_info *i,
                     const char *encoder, const char *input_format, const char *pixel_format,
                     const char *hevc_params) {
    if (!out || !path || !i || !encoder || !input_format || !pixel_format || i->width <= 0 ||
        i->height <= 0 || i->fps_num <= 0 || i->fps_den <= 0)
        return AVERROR(EINVAL);
    *out = NULL;
    enum AVPixelFormat input = av_get_pix_fmt(input_format);
    enum AVPixelFormat output = av_get_pix_fmt(pixel_format);
    int bpp = packed_bytes(input);
    if (!bpp || i->width > INT_MAX / bpp || output == AV_PIX_FMT_NONE)
        return AVERROR(EINVAL);
    const AVCodec *codec = avcodec_find_encoder_by_name(encoder);
    if (!codec)
        return AVERROR_ENCODER_NOT_FOUND;
    ffir_writer *w = av_mallocz(sizeof(*w));
    if (!w)
        return AVERROR(ENOMEM);
    w->row_bytes = bpp * i->width;
    int rc = avformat_alloc_output_context2(&w->fmt, NULL, NULL, path);
    if (rc < 0)
        goto fail;
    AVStream *st = avformat_new_stream(w->fmt, NULL);
    AVCodecContext *enc = w->enc = avcodec_alloc_context3(codec);
    w->frame = av_frame_alloc();
    w->pkt = av_packet_alloc();
    if (!st || !enc || !w->frame || !w->pkt) {
        rc = AVERROR(ENOMEM);
        goto fail;
    }
    enc->width = i->width;
    enc->height = i->height;
    enc->pix_fmt = output;
    enc->framerate = st->avg_frame_rate = (AVRational){i->fps_num, i->fps_den};
    enc->time_base = st->time_base = av_inv_q(enc->framerate);
    enc->colorspace = i->matrix;
    enc->color_range = i->range;
    enc->color_primaries = i->primaries;
    enc->color_trc = i->transfer;
    if (w->fmt->oformat->flags & AVFMT_GLOBALHEADER)
        enc->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;
    AVDictionary *opts = NULL;
    if (!strcmp(encoder, "libx264rgb"))
        av_dict_set(&opts, "qp", "0", 0);
    if (hevc_params)
        av_dict_set(&opts, "x265-params", hevc_params, 0);
    rc = avcodec_open2(enc, codec, &opts);
    if (rc >= 0 && av_dict_count(opts))
        rc = AVERROR_OPTION_NOT_FOUND;
    av_dict_free(&opts);
    if (rc < 0)
        goto fail;
    if ((rc = avcodec_parameters_from_context(st->codecpar, enc)) < 0)
        goto fail;
    if (codec->id == AV_CODEC_ID_HEVC && !strcmp(w->fmt->oformat->name, "mp4"))
        st->codecpar->codec_tag = MKTAG('h', 'v', 'c', '1');
    w->frame->format = output;
    w->frame->width = i->width;
    w->frame->height = i->height;
    if ((rc = av_frame_get_buffer(w->frame, 32)) < 0)
        goto fail;
    w->scale = sws_getContext(i->width, i->height, input, i->width, i->height, output, SWS_BILINEAR,
                              NULL, NULL, NULL);
    if (!w->scale) {
        rc = AVERROR(EINVAL);
        goto fail;
    }
    if ((rc = ffir_configure_scale(w->scale, i->matrix, i->range, i->height, 1)) < 0)
        goto fail;
    if ((rc = avio_open(&w->fmt->pb, path, AVIO_FLAG_WRITE)) < 0)
        goto fail;
    if ((rc = avformat_write_header(w->fmt, NULL)) < 0)
        goto fail;
    w->started = 1;
    *out = w;
    return 0;
fail:
    ffir_writer_close(w);
    return rc;
}

int ffir_writer_write(ffir_writer *w, const uint8_t *data, size_t bytes, int stride) {
    if (!w || !data || stride < w->row_bytes ||
        (size_t)(w->enc->height - 1) > (SIZE_MAX - w->row_bytes) / (size_t)stride ||
        bytes < (size_t)(w->enc->height - 1) * stride + w->row_bytes)
        return AVERROR(EINVAL);
    int rc = av_frame_make_writable(w->frame);
    if (rc < 0)
        return rc;
    const uint8_t *planes[4] = {data};
    int strides[4] = {stride};
    rc =
        sws_scale(w->scale, planes, strides, 0, w->enc->height, w->frame->data, w->frame->linesize);
    if (rc < 0)
        return rc;
    w->frame->pts = w->next++;
    w->frame->duration = 1;
    return encode(w, w->frame);
}
