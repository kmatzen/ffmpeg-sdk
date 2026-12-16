#pragma once
#include "ffir_video.hpp"
#include <climits>
#include <cstring>
#include <opencv2/core.hpp>

namespace ffir {
// OpenCV owns the copy, so callers may modify it and keep it after the next read.
inline cv::Mat read_bgr(VideoReader &reader, bool high_precision = false) {
    auto source = reader.read();
    if (!source)
        return {};
    auto frame = source.convert(high_precision ? "bgr48le" : "bgr24");
    int stride = 0;
    const auto *pixels = frame.plane(0, stride);
    cv::Mat result(frame.info.height, frame.info.width, high_precision ? CV_16UC3 : CV_8UC3);
    for (int y = 0; y < result.rows; ++y)
        std::memcpy(result.ptr(y), pixels + static_cast<ptrdiff_t>(y) * stride,
                    result.cols * result.elemSize());
    return result;
}
inline void write_bgr(VideoWriter &writer, const cv::Mat &image) {
    if (image.empty() || image.cols != writer.width() || image.rows != writer.height() ||
        writer.input_format() != (image.type() == CV_8UC3 ? "bgr24" : "bgr48le") ||
        (image.type() != CV_8UC3 && image.type() != CV_16UC3) || image.step[0] > INT_MAX)
        throw std::invalid_argument("Expected packed BGR image");
    writer.write(image.data, (image.rows - 1) * image.step[0] + image.cols * image.elemSize(),
                 static_cast<int>(image.step[0]));
}
} // namespace ffir
