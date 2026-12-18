#pragma once
#include "ffir_video.h"
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>

namespace ffir {
inline int checked(int result) {
    if (result < 0) {
        char error[256] = {};
        ffir_video_error(result, error, sizeof(error));
        throw std::runtime_error(error);
    }
    return result;
}

class VideoDevice {
    std::shared_ptr<ffir_device> handle;
    friend class Frame;
    friend class VideoReader;

  public:
    explicit VideoDevice(const std::string &name, const char *selector = nullptr) {
        ffir_device *device = nullptr;
        checked(ffir_device_open(&device, name.c_str(), selector));
        handle.reset(device, ffir_device_close);
    }
};

// Copies share a retained frame. A borrowed plane must not outlive its owner.
class Frame {
    std::shared_ptr<ffir_frame> handle;

  public:
    ffir_video_info info{};
    Frame() = default;
    Frame(ffir_frame *f, ffir_video_info metadata)
        : handle(f, ffir_frame_release), info(metadata) {}
    explicit operator bool() const { return bool(handle); }
    ffir_signal signal() const {
        ffir_signal result{};
        checked(ffir_frame_signal(handle.get(), &result));
        return result;
    }
    const char *device() const { return ffir_frame_device(handle.get()); }
    Frame upload(const VideoDevice &device) const {
        ffir_frame *out = nullptr;
        checked(ffir_frame_upload(handle.get(), device.handle.get(), &out));
        return Frame(out, info);
    }
    Frame download() const {
        ffir_frame *out = nullptr;
        checked(ffir_frame_download(handle.get(), &out));
        return Frame(out, info);
    }
    int dynamic_hdr() const { return checked(ffir_frame_dynamic_hdr(handle.get())); }
    const uint8_t *plane(int index, int &stride) const {
        return ffir_frame_plane(handle.get(), index, &stride);
    }
    Frame convert(const char *format, int matrix = 2, int range = 0) const {
        ffir_frame *out = nullptr;
        checked(ffir_frame_convert(handle.get(), format, matrix, range, &out));
        auto converted = info;
        converted.matrix = 0;
        converted.range = 2;
        return Frame(out, converted);
    }
};

class VideoReader {
    std::unique_ptr<ffir_reader, decltype(&ffir_reader_close)> handle{nullptr, ffir_reader_close};

  public:
    ffir_video_info info{};
    VideoReader(const std::string &path, const VideoDevice &device) {
        ffir_reader *reader = nullptr;
        checked(ffir_reader_open_device(&reader, path.c_str(), &info, device.handle.get()));
        handle.reset(reader);
    }
    explicit VideoReader(const std::string &path) {
        ffir_reader *reader = nullptr;
        checked(ffir_reader_open(&reader, path.c_str(), &info));
        handle.reset(reader);
    }
    ffir_signal signal() const {
        ffir_signal result{};
        checked(ffir_reader_signal(handle.get(), &result));
        return result;
    }
    void seek(int64_t index) { checked(ffir_reader_seek_frame(handle.get(), index)); }
    Frame read() {
        ffir_frame *f = nullptr;
        ffir_video_info metadata{};
        checked(ffir_reader_read(handle.get(), &f, &metadata));
        return Frame(f, metadata);
    }
};

class VideoWriter {
    int width_, height_;
    std::string input_;
    std::unique_ptr<ffir_writer, decltype(&ffir_writer_close)> handle{nullptr, ffir_writer_close};

  public:
    VideoWriter(const std::string &path, const ffir_video_info &info, const char *encoder = "ffv1",
                const char *input = "rgb24", const char *pixel_format = "bgr0",
                const char *params = nullptr)
        : width_(info.width), height_(info.height), input_(input) {
        ffir_writer *writer = nullptr;
        checked(
            ffir_writer_open(&writer, path.c_str(), &info, encoder, input, pixel_format, params));
        handle.reset(writer);
    }
    int width() const { return width_; }
    int height() const { return height_; }
    const std::string &input_format() const { return input_; }
    void write(const uint8_t *data, size_t size, int stride) {
        checked(ffir_writer_write(handle.get(), data, size, stride));
    }
    void close() { checked(ffir_writer_close(handle.release())); }
};
} // namespace ffir
